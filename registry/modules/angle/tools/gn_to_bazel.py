#!/usr/bin/env python3
# Copyright 2026 The Android Open Source Project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Writes the Bazel overlay of the `angle` registry module from `gn desc`.

ANGLE builds with GN. This script reads the JSON that
`gn desc <out> "//*" --format=json` prints for one or more platform
configurations (--platform <key>=<desc.json>) and writes, for the shared
libraries named by --root and everything they depend on inside ANGLE:

  <out>/BUILD.bazel                           one rule per GN target (+
                                              objc_library helpers for .mm)
  <out>/gen/angle/angle_commit.h              what //:angle_commit_id makes
  <out>/gen/<platform>/angle/ANGLEShaderProgramVersion.h
                                              what //:angle_program_version_id
                                              makes for each platform
  <out>/third_party/vulkan_memory_allocator/vma.cpp
                                              see VMA_SOURCE

and, in each --module-bazel file, the http_file rules for FETCHED_FILES.

Sources, defines and dependencies are taken from GN as they are, merged across
platforms with Bazel select() only where configurations differ. Compiler flags
are reduced to the ones in KEPT_CFLAGS*, and dependencies on targets outside
ANGLE are replaced through EXTERNAL_DEPS. A dependency that is in neither ANGLE
nor that table stops the script, so that a new ANGLE revision cannot pull in
something unnoticed.

A platform whose rules serve more than one CPU is described for one of them
(macOS for arm64, Windows for x64). --parity <key>=<desc.json> names the
description of another CPU and stops the script unless it translates to the
same rules.

The approach follows ANGLE's own scripts/generate_android_bp.py, which writes
Android.bp from the same `gn desc` JSON.
"""

import argparse
import base64
import collections
import hashlib
import json
import os
import subprocess
import sys

CC_EXTENSIONS = (".c", ".cc", ".cpp")
OBJC_EXTENSIONS = (".m", ".mm")
HEADER_EXTENSIONS = (".h", ".inc")
# Windows resource scripts with the version information of the two DLLs.
# They are not compiled, so the DLLs built here carry none.
RESOURCE_EXTENSIONS = (".rc",)

# Directories of the source tree whose headers the libraries may include.
HEADER_ROOTS = ("include", "src")

# Supported platform configurations, in deterministic output order.
PLATFORMS = {
    "linux_x64": {
        "config_setting": "@goldfish_build//platforms:is_linux_x64",
        "compatible_with": ["@platforms//cpu:x86_64", "@platforms//os:linux"],
        "shlib_ext": ".so",
        "shared_library_linkopts": (
            "-Wl,-soname,{file}",
            "-Wl,-rpath,$$ORIGIN",
        ),
        "flags": "gnu",
        "description": "Linux x64",
    },
    "macos": {
        "config_setting": "@platforms//os:macos",
        "compatible_with": ["@platforms//os:macos"],
        "shlib_ext": ".dylib",
        "shared_library_linkopts": (
            "-Wl,-rpath,@loader_path",
        ),
        "flags": "gnu",
        "description": "macOS",
    },
    # x64 and arm64: see KEPT_CFLAGS.
    "windows": {
        "config_setting": "@platforms//os:windows",
        "compatible_with": ["@platforms//os:windows"],
        "shlib_ext": ".dll",
        "shared_library_linkopts": (),
        "flags": "clang-cl",
        "description": "Windows",
    },
}

# GN targets outside ANGLE that ANGLE targets depend on directly, and the
# Bazel labels that stand in for them. An empty list drops the dependency.
EXTERNAL_DEPS = {
    "//third_party/abseil-cpp/absl/container:flat_hash_map": [
        "@abseil-cpp//absl/container:flat_hash_map",
    ],
    "//third_party/abseil-cpp/absl/container:flat_hash_set": [
        "@abseil-cpp//absl/container:flat_hash_set",
    ],
    "//third_party/spirv-headers/src:spv_headers": [
        "@spirv_headers//:spirv_cpp_headers",
    ],
    "//third_party/spirv-tools/src:spvtools_headers": [
        "@spirv_tools//:spirv_tools",
    ],
    "//third_party/spirv-tools/src:spvtools_val": [
        "@spirv_tools//:spirv_tools",
    ],
    "//third_party/vulkan-headers/src:vulkan_headers": [
        "@vulkan-headers//:vulkan_headers",
    ],
    # The header comes from the vulkan_memory_allocator module; its
    # implementation is compiled here, with ANGLE's settings (see
    # CHROMIUM_TARGETS).
    "//third_party/vulkan_memory_allocator:vulkan_memory_allocator": [
        ":vulkan_memory_allocator",
        "@vulkan_memory_allocator//:vulkan_memory_allocator",
    ],
    # Chromium's wrapper around zlib (see CHROMIUM_TARGETS), and what it
    # wraps.
    "//third_party/zlib/google:compression_utils_portable": [
        ":compression_utils_portable",
    ],
    "//third_party/zlib:zlib": [
        "@zlib",
    ],
    # Chromium's own C++ runtime and link settings: the Bazel toolchain has
    # its own.
    "//buildtools/third_party/libc++:all_modules": [],
    "//build/config:shared_library_deps": [],
    # A copy of the Vulkan loader (and mock ICD for ANGLE tests) placed next to
    # the libraries by GN. The emulator ships its own loader and ICDs.
    "//third_party/vulkan-loader/src:libvulkan": [],
    "//third_party/vulkan-tools/src:VkICD_mock_icd": [],
}

# ANGLE targets that are left out, with the GN type they must have.
DROPPED_TARGETS = {
    # Copies d3dcompiler_47.dll from the Windows SDK to the build directory,
    # for the Direct3D back end, which is not built.
    "//:copy_compiler_dll": "copy",
}

# GN actions whose outputs this script writes itself (label -> template).
GENERATED_HEADERS = {
    "//:angle_commit_id": "gen/angle/angle_commit.h",
    "//:angle_program_version_id": "gen/{platform}/angle/ANGLEShaderProgramVersion.h",
}

# Apple frameworks used directly by ANGLE's macOS .mm files that upstream GN
# only lists on the Metal/GL backends (omitted when building Vulkan-only) or on
# angle_gpu_info_util rather than angle_common.
EXTRA_MACOS_FRAMEWORKS = {
    # apple_platform_utils.mm calls IOServiceGetMatchingService / CFRelease.
    "//:angle_common": ("CoreFoundation", "IOKit"),
    # DisplayVkMac.mm, WindowSurfaceVkMac.mm, IOSurfaceSurfaceVkMac.mm use
    # Cocoa, CAMetalLayer (QuartzCore), and IOSurface APIs.
    "//src/libANGLE/renderer/vulkan:angle_vulkan_backend": (
        "Cocoa",
        "IOSurface",
        "QuartzCore",
    ),
}

# GN targets of other repositories in ANGLE's checkout that no Bazel module
# provides. HEADER has their rules. Listed here is what GN must report for
# those rules to stay right: the sources, and the dependencies outside ANGLE.
# A change in a new ANGLE revision stops the script.
VMA_LABEL = "//third_party/vulkan_memory_allocator:vulkan_memory_allocator"
ZLIB_WRAPPER_LABEL = "//third_party/zlib/google:compression_utils_portable"
CHROMIUM_TARGETS = {
    VMA_LABEL: {
        "sources": [
            "//third_party/vulkan_memory_allocator/include/vk_mem_alloc.h",
            "//third_party/vulkan_memory_allocator/vma.cpp",
        ],
        "deps": ["//third_party/vulkan-headers/src:vulkan_headers"],
    },
    ZLIB_WRAPPER_LABEL: {
        "sources": [
            "//third_party/zlib/google/compression_utils_portable.cc",
            "//third_party/zlib/google/compression_utils_portable.h",
        ],
        "deps": ["//third_party/zlib:zlib"],
    },
}

# Source files of those targets that the build downloads, one by one, at the
# revision in ANGLE's DEPS file: http_file name -> (DEPS entry, path in that
# repository). Third-party source is not checked in next to the build files,
# and the archives of googlesource.com are not byte-stable, but the single
# files it serves are: base64 text, which a genrule in HEADER decodes.
FETCHED_FILES = {
    "chromium_zlib_compression_utils_portable_cc": (
        "third_party/zlib", "google/compression_utils_portable.cc"),
    "chromium_zlib_compression_utils_portable_h": (
        "third_party/zlib", "google/compression_utils_portable.h"),
}

# The shell function with which that genrule decodes one file ($$ is Bazel's
# escape for $). It tries the option that GNU coreutils and macOS share, then
# the one of BusyBox.
DECODE_FUNCTION = ("decode() { base64 --decode < $$1 > $$2 2>/dev/null || "
                   "base64 -d < $$1 > $$2; };")

# The http_file rules go between these two lines of MODULE.bazel.
MODULE_BEGIN = "# BEGIN gn_to_bazel.py\n"
MODULE_END = "# END gn_to_bazel.py\n"

# In ANGLE's checkout the allocator comes from Chromium's mirror, which adds
# a vma.cpp next to the header. The module here has the header only, on its
# include path, so the overlay has its own copy of those few lines.
VMA_SOURCE_PATH = "third_party/vulkan_memory_allocator/vma.cpp"
VMA_SOURCE = '''\
// Copyright 2026 The Android Open Source Project
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//      http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Written by gn_to_bazel.py. Compiles the implementation of the Vulkan
// Memory Allocator, a single-header library, for ANGLE.

#include <vulkan/vulkan.h>

#define VMA_IMPLEMENTATION
#include "vk_mem_alloc.h"
'''

# Module-definition file with the exported symbols of each shared library.
# ANGLE uses these on Windows; @goldfish_build turns them into the Linux and
# macOS equivalents.
DEF_FILES = {
    "//:libEGL": "src/libEGL/libEGL_autogen.def",
    "//:libGLESv2": "src/libGLESv2/libGLESv2_autogen.def",
}

# Defines that describe Chromium's toolchain, C library, or CPU intrinsics that
# the compiler already predefines, not ANGLE.
DROPPED_DEFINE_PREFIXES = (
    "CR_LIBCXX_REVISION=",
    "CR_XCODE_BUILD=",
    "DYNAMIC_ANNOTATIONS_ENABLED=",
    "NVALGRIND",
    "_FILE_OFFSET_BITS=",
    "_FORTIFY_SOURCE=",
    "_GNU_SOURCE",
    "_LARGEFILE64_SOURCE",
    "_LARGEFILE_SOURCE",
    "_LIBCPP_",
    "_LIBCXXABI_",
    "__ARM_NEON__",
    "__STDC_CONSTANT_MACROS",
    "__STDC_FORMAT_MACROS",
    # The Windows version that the SDK headers target. The Bazel toolchain
    # defines the three for every target, later on the command line, so its
    # values would apply in any case.
    "NTDDI_VERSION=",
    "WINVER=",
    "_WIN32_WINNT=",
)

# The only compiler flags taken over from GN: the ones that select the
# language or the instruction set, or change what the code means. Everything
# else GN lists belongs to Chromium's toolchain (warnings, hardening, debug
# info, optimization level) and is left to the Bazel toolchain.
#
# "clang-cl" has the Windows spellings of the same flags; clang-cl has no
# strict aliasing, symbol visibility or C++ exceptions to switch off. It does
# not keep -msse3, the one flag in which GN's x64 and arm64 builds differ:
# the Bazel toolchain builds all x64 code for SSE4.2.
KEPT_CFLAGS = {
    "gnu": (
        "-ffp-contract=off",
        "-fno-delete-null-pointer-checks",
        "-fno-math-errno",
        "-fno-strict-aliasing",
        "-fno-strict-overflow",
        "-fvisibility=hidden",
        "-msse3",
    ),
    "clang-cl": (
        "/clang:-ffp-contract=off",
        "-fno-delete-null-pointer-checks",
        "/clang:-fno-math-errno",
        "/clang:-fno-strict-overflow",
        "/Zc:twoPhase",
    ),
}
KEPT_CFLAGS_CC = {
    "gnu": (
        "-fno-exceptions",
        "-fno-rtti",
        "-fvisibility-inlines-hidden",
        "-std=c++20",
    ),
    "clang-cl": (
        "/GR-",
        "/std:c++20",
    ),
}
KEPT_CFLAGS_C = {
    "gnu": ("-std=c11",),
    "clang-cl": ("/std:c11",),
}

# Added to every rule: ANGLE's warning flags are tuned to Chromium's compiler
# and are not taken over, so warnings are turned off for this third-party
# code.
EXTRA_COPTS = ("-w",)

# Minimum number of targets (or items) before factoring a repeated set into a
# top-level BUILD constant.
MIN_FACTORED_USERS = 2

# Named groups of defines factored into top-level constants when shared by at
# least MIN_FACTORED_USERS targets. Each entry is
# (constant_name, predicate, require_platform_subset): every target on a
# platform with matching defines must carry the same matched set for that
# platform; require_platform_subset skips the group unless it varies across
# platforms.
NAMED_DEFINE_GROUPS = (
    ("_ABSEIL_DEFINES",
     lambda x: x.startswith("ABSL_") or x == "ANGLE_USE_ABSEIL", False),
    ("_VULKAN_PLATFORM_DEFINES",
     lambda x: x.startswith("VK_USE_PLATFORM_"), False),
    ("_CUSTOM_LIBVULKAN_DEFINES",
     lambda x: x == "ANGLE_USE_CUSTOM_LIBVULKAN", True),
)

HEADER = '''\
# Generated by gn_to_bazel.py from `gn desc` of ANGLE {commit}
# ({config}). Do not edit: change the script or its arguments and run it
# again, see README.md of the angle registry module.

load("@goldfish_build//rules:symbol_exports.bzl", "cc_exported_shared_library")
load("@rules_cc//cc:defs.bzl", {rules_cc_loads})
load("@rules_license//rules:license.bzl", "license")

package(
    default_applicable_licenses = [":license"],
    default_visibility = ["//visibility:private"],
)

license(
    name = "license",
    package_name = "angle",
    copyright_notice = "Copyright The ANGLE Project Authors",
    license_kinds = [
        # ANGLE and third_party/zlib/google (Chromium).
        "@rules_license//licenses/spdx:BSD-3-Clause",
        # src/common/third_party/xxhash.
        "@rules_license//licenses/spdx:BSD-2-Clause",
        # src/third_party/volk.
        "@rules_license//licenses/spdx:MIT",
    ],
    license_text = "LICENSE",
    package_url = "https://chromium.googlesource.com/angle/angle",
    visibility = ["//visibility:public"],
)

exports_files(["LICENSE"])

# The GN configurations this file was generated from.
_COMPATIBLE_WITH = {compatible_with}

_COPTS = {copts}

_CXXOPTS = {cxxopts}

_CONLYOPTS = {conlyopts}
{shared_constants}
# Every header of the library sources. GN lists headers per target but does
# not check the lists, so they are globbed instead; what is compiled, with
# which defines and against which dependencies, comes from GN target by
# target below.
cc_library(
    name = "angle_headers",
    includes = {includes},
    target_compatible_with = _COMPATIBLE_WITH,
    textual_hdrs = glob(
        {header_globs},
        exclude = ["src/tests/**"],
    ){program_version_hdrs},
)

# Chromium's zlib wrapper (third_party/zlib/google in a Chromium checkout),
# built against the zlib module. MODULE.bazel downloads its files as Gitiles
# serves single files: in base64. GNU and BSD base64 decode with --decode;
# BusyBox, the shell of the Windows build hosts, may only know -d.
genrule(
    name = "chromium_zlib_wrapper",
    srcs = {fetched_srcs},
    outs = {fetched_outs},
    cmd = " ".join({fetched_cmds}),
    target_compatible_with = _COMPATIBLE_WITH,
)

cc_library(
    name = "compression_utils_portable",
    srcs = ["third_party/zlib/google/compression_utils_portable.cc"],
    hdrs = ["third_party/zlib/google/compression_utils_portable.h"],
    copts = {zlib_copts},
    cxxopts = {zlib_cxxopts},
    includes = ["third_party/zlib/google"],
    local_defines = {zlib_defines},
    target_compatible_with = _COMPATIBLE_WITH,
    deps = ["@zlib"],
)

# The implementation of the Vulkan Memory Allocator, a single-header library,
# compiled once with the settings of ANGLE's GN build
# (third_party/vulkan_memory_allocator in an ANGLE checkout).
cc_library(
    name = "vulkan_memory_allocator",
    srcs = ["third_party/vulkan_memory_allocator/vma.cpp"],
    copts = {vma_copts},
    cxxopts = {vma_cxxopts},
    local_defines = {vma_defines},
    target_compatible_with = _COMPATIBLE_WITH,
    deps = [
        "@vulkan-headers//:vulkan_headers",
        "@vulkan_memory_allocator//:vulkan_memory_allocator",
    ],
    alwayslink = True,
)

# libEGL loads libGLESv2 from its own directory, so the two belong together.
filegroup(
    name = "gles_drivers",
    srcs = {gles_drivers_srcs},
    target_compatible_with = _COMPATIBLE_WITH,
    visibility = ["//visibility:public"],
)
'''


def is_angle_label(label):
    return not label.startswith(
        ("//third_party/", "//build/", "//buildtools/", "//testing/"))


def target_name(label):
    return label.rsplit(":", 1)[1]


def repo_path(gn_path):
    """'//src/foo.cpp' -> 'src/foo.cpp'."""
    if not gn_path.startswith("//"):
        raise ValueError("not a source-absolute GN path: %s" % gn_path)
    return gn_path[2:]


def bazel_define(define):
    """Bazel splits defines like a shell would: keep quotes and '$'."""
    return (define.replace("\\", "\\\\").replace('"', '\\"')
            .replace("$", "$$"))


def starlark_string(value):
    return '"%s"' % value.replace("\\", "\\\\").replace('"', '\\"')


def starlark_list(values, indent):
    if not values:
        return "[]"
    pad = " " * (indent + 4)
    lines = ["["] + ["%s%s," % (pad, starlark_string(v)) for v in values]
    return "\n".join(lines) + "\n" + " " * indent + "]"


def starlark_select(branches, indent, include_default=True):
    """Formats a Bazel select({...}) mapping config_setting -> list[str]."""
    pad = " " * (indent + 4)
    lines = ["select({"]
    for key, values in branches:
        lines.append("%s%s: %s," % (
            pad, starlark_string(key), starlark_list(values, indent + 4)))
    if include_default:
        lines.append('%s"//conditions:default": [],' % pad)
    lines.append(" " * indent + "})")
    return "\n".join(lines)


def merge_list_expr(per_platform, platforms, indent, preserve_order=False):
    """Merges platform -> list[str] into a plain list or common + select()."""
    if len(platforms) == 1:
        return starlark_list(per_platform[platforms[0]], indent)

    sets = [set(per_platform[p]) for p in platforms]
    common_set = set.intersection(*sets)
    if preserve_order:
        common = [x for x in per_platform[platforms[0]] if x in common_set]
    else:
        common = sorted(common_set)

    branches = []
    for p in platforms:
        if preserve_order:
            extra = [x for x in per_platform[p] if x not in common_set]
        else:
            extra = sorted(set(per_platform[p]) - common_set)
        if extra:
            branches.append((PLATFORMS[p]["config_setting"], extra))

    if not branches:
        return starlark_list(common, indent)
    sel = starlark_select(branches, indent)
    if not common:
        return sel
    return "%s + %s" % (starlark_list(common, indent), sel)


def header_globs(angle_root):
    """Header glob patterns. Bazel rejects a pattern that matches nothing."""
    patterns = ["gen/angle/*.h"]
    for root in HEADER_ROOTS:
        found = set()
        for _, _, names in os.walk(os.path.join(angle_root, root)):
            found.update(os.path.splitext(name)[1] for name in names)
        patterns += ["%s/**/*%s" % (root, extension)
                     for extension in HEADER_EXTENSIONS if extension in found]
    return sorted(set(patterns))


def fetched_path(name):
    """Where a file of FETCHED_FILES is in ANGLE's checkout."""
    dep, path = FETCHED_FILES[name]
    return dep + "/" + path


def decode_commands():
    """The shell command that decodes FETCHED_FILES, in the parts to join."""
    calls = ["decode $(execpath @%s//file) $(execpath %s)"
             % (name, fetched_path(name)) for name in FETCHED_FILES]
    return ([DECODE_FUNCTION] + [call + " &&" for call in calls[:-1]]
            + calls[-1:])


def http_file_rules(angle_root):
    """The http_file rules of FETCHED_FILES, as MODULE.bazel text."""
    scope = {"Var": lambda name: "{%s}" % name, "Str": str}
    with open(os.path.join(angle_root, "DEPS")) as f:
        exec(f.read(), scope)  # DEPS is a Python file by design.
    rules = []
    for name, (dep, path) in FETCHED_FILES.items():
        entry = scope["deps"][dep]
        url = (entry["url"] if isinstance(entry, dict) else entry).format(
            **{k: v for k, v in scope["vars"].items() if isinstance(v, str)})
        repository, revision = url.rsplit("@", 1)
        local = os.path.join(angle_root, fetched_path(name))
        if not os.path.isfile(local):
            sys.exit("%s is missing: gn_desc.py fetches it (EXTRA_FILES), a "
                     "gclient checkout has it." % local)
        with open(local, "rb") as f:
            # What Gitiles sends for ?format=TEXT: the content in base64,
            # without line breaks.
            body = base64.b64encode(f.read())
        rules.append(
            "http_file(\n"
            '    name = "%s",\n'
            '    downloaded_file_path = "%s.base64",\n'
            '    integrity = "sha256-%s",\n'
            '    url = "%s/+/%s/%s?format=TEXT",\n'
            ")\n" % (
                name, os.path.basename(path),
                base64.b64encode(hashlib.sha256(body).digest()).decode(),
                repository, revision, path))
    return "\n".join(rules)


def update_module_bazel(path, rules):
    with open(path) as f:
        text = f.read()
    if text.count(MODULE_BEGIN) != 1 or text.count(MODULE_END) != 1:
        sys.exit("%s needs exactly one line %r and one line %r for the "
                 "http_file rules to go between."
                 % (path, MODULE_BEGIN.strip(), MODULE_END.strip()))
    head, _, rest = text.partition(MODULE_BEGIN)
    _, _, tail = rest.partition(MODULE_END)
    with open(path, "w") as f:
        f.write(head + MODULE_BEGIN + rules + MODULE_END + tail)


class PlatformDesc:
    """Walks and extracts one platform's `gn desc` JSON."""

    def __init__(self, platform, desc, gn_out, roots):
        self.platform = platform
        self.spec = PLATFORMS[platform]
        self.desc = desc
        self.gn_out = gn_out.rstrip("/") + "/"  # e.g. "//out/linux_x64/"
        self.roots = roots
        self.targets = []  # ANGLE labels in dependency order
        self.chromium = []  # labels of CHROMIUM_TARGETS depended on
        self.dropped_cflags = collections.Counter()
        self.dropped_defines = collections.Counter()
        self._walk_all()

    def _walk_all(self):
        seen = set()

        def walk(label, parent):
            if label in seen:
                return
            if not is_angle_label(label):
                if label not in EXTERNAL_DEPS:
                    sys.exit(
                        "[%s] %s depends on %s, which is outside ANGLE and "
                        "not in EXTERNAL_DEPS. Add it there (mapped to a "
                        "Bazel label, or to [] if the Bazel toolchain already "
                        "provides it) and run again."
                        % (self.platform, parent, label))
                if label in CHROMIUM_TARGETS and label not in self.chromium:
                    self.chromium.append(label)
                return
            target = self.desc[label]
            if label in DROPPED_TARGETS:
                if target["type"] != DROPPED_TARGETS[label]:
                    sys.exit("[%s] %s is in DROPPED_TARGETS as a %s target, "
                             "but GN reports the type %s: look at what it "
                             "does now."
                             % (self.platform, label, DROPPED_TARGETS[label],
                                target["type"]))
                return
            seen.add(label)
            if target["type"] == "action" and label not in GENERATED_HEADERS:
                sys.exit(
                    "[%s] %s depends on the action %s, which this script does "
                    "not know how to reproduce. Add its output to "
                    "GENERATED_HEADERS and write it in main()."
                    % (self.platform, parent, label))
            for dep in target.get("deps", []):
                walk(dep, label)
            self.targets.append(label)

        for root in self.roots:
            if root not in self.desc:
                sys.exit("[%s] --root %s is not in the gn desc output."
                         % (self.platform, root))
            walk(root, "--root")
        for label, expected in CHROMIUM_TARGETS.items():
            if label not in self.chromium:
                continue
            target = self.desc[label]
            got = {
                "sources": sorted(target.get("sources", [])),
                "deps": sorted(d for d in target.get("deps", [])
                               if EXTERNAL_DEPS.get(d) != []),
            }
            if got != expected:
                sys.exit("[%s] %s changed in this ANGLE revision:\n"
                         "  GN reports %s\n  expected  %s\nUpdate "
                         "CHROMIUM_TARGETS, its rule in HEADER, and "
                         "FETCHED_FILES or VMA_SOURCE."
                         % (self.platform, label, got, expected))
        names = collections.Counter(
            [target_name(t) for t in self.targets] +
            [target_name(t) for t in self.chromium])
        clashes = sorted(n for n, c in names.items() if c > 1)
        if clashes:
            sys.exit("[%s] GN targets in different directories share a name, "
                     "which one Bazel package cannot hold: %s"
                     % (self.platform, clashes))

    def shlib_name(self, label):
        target = self.desc[label]
        return target.get("output_name", target_name(label)) + self.spec["shlib_ext"]

    def cc_srcs(self, label):
        out = []
        for src in self.desc[label].get("sources", []):
            if src.startswith(self.gn_out):
                sys.exit("[%s] %s compiles the generated file %s; only "
                         "generated headers are supported."
                         % (self.platform, label, src))
            ext = os.path.splitext(src)[1]
            if ext in CC_EXTENSIONS:
                out.append(repo_path(src))
            elif ext == ".def":
                # GN lists it on Windows only; the rule uses DEF_FILES on
                # every platform.
                if repo_path(src) != DEF_FILES.get(label):
                    sys.exit("[%s] %s exports the symbols of %s, DEF_FILES "
                             "has %s." % (self.platform, label, src,
                                          DEF_FILES.get(label)))
            elif ext not in (OBJC_EXTENSIONS + HEADER_EXTENSIONS
                             + RESOURCE_EXTENSIONS):
                sys.exit("[%s] %s lists %s: add the extension to the header "
                         "glob or to CC_EXTENSIONS/OBJC_EXTENSIONS."
                         % (self.platform, label, src))
        return sorted(out)

    def objc_srcs(self, label):
        out = []
        for src in self.desc[label].get("sources", []):
            ext = os.path.splitext(src)[1]
            if ext in OBJC_EXTENSIONS:
                out.append(repo_path(src))
        return sorted(out)

    def objc_uses_arc(self, label):
        target = self.desc[label]
        return ("-fobjc-arc" in target.get("cflags_objcc", [])
                or "-fobjc-arc" in target.get("cflags_objc", []))

    def defines(self, label):
        out = []
        for define in self.desc[label].get("defines", []):
            if define.startswith(DROPPED_DEFINE_PREFIXES):
                self.dropped_defines[define] += 1
            else:
                out.append(define)
        return sorted(set(out))

    def _kept(self, label, key, table):
        kept = table[self.spec["flags"]]
        flags = self.desc[label].get(key, [])
        for flag in flags:
            if flag not in kept:
                self.dropped_cflags[flag] += 1
        return [f for f in kept if f in flags]

    def copts(self, label):
        return self._kept(label, "cflags", KEPT_CFLAGS) + list(EXTRA_COPTS)

    def cxxopts(self, label):
        return self._kept(label, "cflags_cc", KEPT_CFLAGS_CC)

    def conlyopts(self, label):
        return self._kept(label, "cflags_c", KEPT_CFLAGS_C)

    def objccopts(self, label):
        return (self._kept(label, "cflags", KEPT_CFLAGS)
                + self._kept(label, "cflags_objcc", KEPT_CFLAGS_CC)
                + list(EXTRA_COPTS))

    def base_deps(self, label):
        """Dependencies of label from GN, without any synthetic _objc helper."""
        out = {":angle_headers"}
        for dep in self.desc[label].get("deps", []):
            if not is_angle_label(dep):
                out.update(EXTERNAL_DEPS[dep])
            elif dep in DROPPED_TARGETS:
                continue
            elif dep in GENERATED_HEADERS:
                continue  # the header is part of :angle_headers
            elif self.desc[dep]["type"] == "shared_library":
                continue  # loaded at run time, not linked in
            else:
                out.add(":" + target_name(dep))
        return sorted(out)

    def deps(self, label):
        out = set(self.base_deps(label))
        if self.objc_srcs(label):
            out.add(":%s_objc" % target_name(label))
        return sorted(out)

    def linkopts(self, label):
        out = set()
        for lib in self.desc[label].get("libs", []):
            if "/" in lib:
                continue  # Chromium's compiler runtime, by absolute path
            # On Windows GN names the import library file, which the linker
            # takes as it is.
            out.add(lib if lib.endswith(".lib") else "-l" + lib)
        out = sorted(out)
        if self.desc[label]["type"] == "shared_library":
            file_name = self.shlib_name(label)
            out = [option.format(file=file_name)
                   for option in self.spec["shared_library_linkopts"]] + out
        return out

    def sdk_frameworks(self, label):
        out = set(EXTRA_MACOS_FRAMEWORKS.get(label, ()))
        for fw in self.desc[label].get("frameworks", []):
            out.add(fw[:-len(".framework")] if fw.endswith(".framework") else fw)
        return sorted(out)

    def include_dirs(self):
        """ANGLE's own include directories, as paths in the Bazel repo."""
        out = set()
        for label in self.targets:
            for inc in self.desc[label].get("include_dirs", []):
                if inc.startswith(self.gn_out):
                    # gen/ and gen/angle/ are wired explicitly via HEADER so
                    # per-platform ANGLEShaderProgramVersion.h stays isolated.
                    rel = inc[len(self.gn_out):].strip("/")
                    if rel not in ("gen", "gen/angle"):
                        out.add(rel)
                elif is_angle_label(inc):
                    out.add(repo_path(inc).strip("/") or ".")
        return sorted(out)


def _strip_group(per_platform, platforms, group):
    """If group covers every platform in platforms (non-trivially), returns
    per_platform with group removed; otherwise None.
    """
    if (not any(group.values())
            or not any(group[p] for p in platforms)
            or not all(group[p] <= set(per_platform[p]) for p in platforms)):
        return None
    return {p: sorted(set(per_platform[p]) - group[p]) for p in platforms}


class MultiPlatformGenerator:
    """Merges one or more PlatformDesc graphs into one BUILD.bazel."""

    def __init__(self, platform_descs):
        # Preserve canonical PLATFORMS ordering.
        self.platforms = [p for p in PLATFORMS if p in platform_descs]
        self.descs = platform_descs
        self.all_targets = sorted(
            {t for d in self.descs.values() for t in d.targets})

    def _platforms_for(self, label):
        return [p for p in self.platforms if label in self.descs[p].targets]

    def _compatible_with_expr(self, platforms, indent, use_global=True):
        if use_global and platforms == self.platforms:
            return "_COMPATIBLE_WITH"
        if len(platforms) == 1:
            return starlark_list(PLATFORMS[platforms[0]]["compatible_with"], indent)
        branches = [(PLATFORMS[p]["config_setting"], []) for p in platforms]
        pad = " " * (indent + 4)
        lines = ["select({"]
        for key, _ in branches:
            lines.append("%s%s: []," % (pad, starlark_string(key)))
        lines.append('%s"//conditions:default": ["@platforms//:incompatible"],' % pad)
        lines.append(" " * indent + "})")
        return "\n".join(lines)

    def _opts_expr(self, per_platform, common, name, platforms, indent):
        if all(per_platform[p] == common[p] for p in platforms):
            return name
        return merge_list_expr(per_platform, platforms, indent,
                               preserve_order=True)

    def _common_per_platform(self, getter, filter_fn, min_count=1):
        out = {}
        for p in self.platforms:
            d = self.descs[p]
            labels = [t for t in d.targets if filter_fn(d, t)]
            values = collections.Counter(
                tuple(getter(d, t)) for t in labels if getter(d, t))
            if values and values.most_common(1)[0][1] >= min_count:
                out[p] = list(values.most_common(1)[0][0])
            else:
                out[p] = []
        return out

    def _match_define_group(self, compiled_defs, covered, predicate,
                            require_platform_subset):
        """Extracts a per-platform define set matching predicate if every
        matching target on each platform carries the same set and at least
        MIN_FACTORED_USERS targets use it.
        """
        group = {}
        targets = set()
        for p in self.platforms:
            per_target = []
            for t, defs in compiled_defs[p].items():
                matched = frozenset(
                    x for x in defs if predicate(x) and x not in covered[p])
                if matched:
                    per_target.append((t, matched))
            distinct = {m for _, m in per_target}
            if len(distinct) == 1:
                group[p] = set(next(iter(distinct)))
                targets.update(t for t, _ in per_target)
            else:
                group[p] = set()
        active = sum(1 for v in group.values() if v)
        if len(targets) < MIN_FACTORED_USERS or active == 0:
            return None
        if require_platform_subset and active == len(self.platforms):
            return None
        return group

    def _compute_define_groups(self):
        """Factors shared defines into top-level BUILD constants.

        Returns (define_groups, const_blocks): define_groups is an ordered list
        of (constant_name, per_platform_sets) for stripping from rules;
        const_blocks are the Starlark assignments for HEADER.
        """
        compiled_defs = {}
        base = {}
        angle = {}
        for p in self.platforms:
            d = self.descs[p]
            compiled = [t for t in d.targets if d.cc_srcs(t)] + list(d.chromium)
            compiled_defs[p] = {
                t: {bazel_define(x) for x in d.defines(t)} for t in compiled
            }
            sets = list(compiled_defs[p].values())
            base[p] = set.intersection(*sets) if sets else set()
            fp_sets = [
                compiled_defs[p][t] for t in d.targets
                if d.cc_srcs(t) and not t.startswith("//src/third_party/")
            ]
            angle[p] = set.intersection(*fp_sets) if fp_sets else set()

        angle_extra = {p: sorted(angle[p] - base[p]) for p in self.platforms}
        has_base = any(base.values())
        has_angle = any(angle_extra.values())
        if not has_angle:
            angle = {p: set() for p in self.platforms}
        covered = {p: base[p] | angle[p] for p in self.platforms}

        const_blocks = []
        define_groups = []
        if has_base:
            const_blocks.append("_DEFINES = %s\n" % merge_list_expr(
                {p: sorted(base[p]) for p in self.platforms},
                self.platforms, 0))
        if has_angle:
            angle_expr = merge_list_expr(angle_extra, self.platforms, 0)
            if has_base:
                angle_expr = "_DEFINES + " + angle_expr
            const_blocks.append("_ANGLE_DEFINES = %s\n" % angle_expr)
            # _ANGLE_DEFINES is a superset of _DEFINES, so strip it first.
            define_groups.append(("_ANGLE_DEFINES", angle))
        if has_base:
            define_groups.append(("_DEFINES", base))

        for name, predicate, require_subset in NAMED_DEFINE_GROUPS:
            group = self._match_define_group(
                compiled_defs, covered, predicate, require_subset)
            if group is not None:
                const_blocks.append("%s = %s\n" % (
                    name, merge_list_expr(
                        {p: sorted(group[p]) for p in self.platforms},
                        self.platforms, 0)))
                define_groups.append((name, group))

        return define_groups, const_blocks

    def _compute_objc_copts(self):
        """Common compiler flags and -D defines shared by objc_library rules."""
        objc_platforms = [
            p for p in self.platforms
            if sum(1 for t in self.descs[p].targets
                   if self.descs[p].objc_srcs(t)) >= MIN_FACTORED_USERS
        ]
        out = {}
        for p in objc_platforms:
            d = self.descs[p]
            labels = [t for t in d.targets if d.objc_srcs(t)]
            flag_sets = [set(d.objccopts(t)) for t in labels]
            common_flags_set = set.intersection(*flag_sets)
            common_flags = [f for f in d.objccopts(labels[0])
                            if f in common_flags_set]
            def_sets = [set(d.defines(t)) for t in labels]
            common_defs = ["-D" + x for x in sorted(set.intersection(*def_sets))]
            common = common_flags + common_defs
            if common:
                name = ("_OBJC_COPTS" if len(objc_platforms) == 1
                        else "_%s_OBJC_COPTS" % p.upper())
                out[p] = (name, common)
        return out

    def _compute_shlib_linkopts(self):
        """Common non-flag linkopts shared across shared_library targets."""
        out = {}
        for p in self.platforms:
            d = self.descs[p]
            shlibs = [t for t in d.targets
                      if d.desc[t]["type"] == "shared_library"]
            if len(shlibs) < MIN_FACTORED_USERS:
                out[p] = set()
                continue
            sets = [
                {x for x in d.linkopts(t) if not x.startswith("-Wl,")}
                for t in shlibs
            ]
            inter = set.intersection(*sets)
            out[p] = inter if len(inter) >= MIN_FACTORED_USERS else set()
        return out

    def _strip_define_groups(self, per_platform, platforms, define_groups):
        prefix = []
        rem = {p: sorted(per_platform[p]) for p in platforms}
        for name, group in define_groups:
            stripped = _strip_group(rem, platforms, group)
            if stripped is not None:
                prefix.append(name)
                rem = stripped
        return prefix, rem

    def _defines_expr(self, per_platform, platforms, indent, define_groups):
        prefix, rem = self._strip_define_groups(
            per_platform, platforms, define_groups)
        terms = list(prefix)
        if any(rem.values()):
            terms.append(merge_list_expr(rem, platforms, indent))
        return " + ".join(terms) if terms else "[]"

    def _linkopts_expr(self, per_platform, platforms, indent, common_linkopts):
        rem = _strip_group(per_platform, platforms, common_linkopts)
        if rem is None:
            return merge_list_expr(per_platform, platforms, indent)
        if not any(rem.values()):
            return "_LINKOPTS"
        return "_LINKOPTS + " + merge_list_expr(rem, platforms, indent)

    def build_file(self, commit, config, angle_root):
        common_copts = self._common_per_platform(
            lambda d, t: d.copts(t), lambda d, t: bool(d.cc_srcs(t)))
        common_cxxopts = self._common_per_platform(
            lambda d, t: d.cxxopts(t),
            lambda d, t: any(not s.endswith(".c") for s in d.cc_srcs(t)))
        common_conlyopts = self._common_per_platform(
            lambda d, t: d.conlyopts(t),
            lambda d, t: any(s.endswith(".c") for s in d.cc_srcs(t)))
        common_linkopts_list = self._common_per_platform(
            lambda d, t: d.linkopts(t),
            lambda d, t: d.desc[t]["type"] != "shared_library",
            min_count=MIN_FACTORED_USERS)
        common_linkopts = {
            p: set(v) for p, v in common_linkopts_list.items()
        }
        define_groups, const_blocks = self._compute_define_groups()
        objc_copts = self._compute_objc_copts()
        shlib_linkopts = self._compute_shlib_linkopts()

        for p in self.platforms:
            if p in objc_copts:
                name, vals = objc_copts[p]
                const_blocks.append("%s = %s\n" % (name, starlark_list(vals, 0)))
        if any(common_linkopts_list.values()):
            const_blocks.append("_LINKOPTS = %s\n" % merge_list_expr(
                common_linkopts_list, self.platforms, 0))
        if any(shlib_linkopts.values()):
            shlib_extends_linkopts = (
                any(common_linkopts.values())
                and all(common_linkopts[p] <= shlib_linkopts[p]
                        for p in self.platforms if common_linkopts[p])
            )
            if shlib_extends_linkopts:
                shlib_extra = {
                    p: sorted(shlib_linkopts[p] - common_linkopts[p])
                    for p in self.platforms
                }
                shlib_expr = ("_LINKOPTS + "
                              + merge_list_expr(shlib_extra, self.platforms, 0)
                              if any(shlib_extra.values()) else "_LINKOPTS")
            else:
                shlib_expr = merge_list_expr(
                    {p: sorted(shlib_linkopts[p]) for p in self.platforms},
                    self.platforms, 0)
            const_blocks.append("_SHLIB_LINKOPTS = %s\n" % shlib_expr)
        shared_constants = ("\n" + "\n".join(const_blocks)
                            if const_blocks else "")

        zlib, vma = ZLIB_WRAPPER_LABEL, VMA_LABEL
        for p in self.platforms:
            missing = [t for t in (zlib, vma) if t not in self.descs[p].chromium]
            if missing:
                sys.exit("[%s] HEADER has rules for %s, which nothing depends "
                         "on any more: remove them." % (p, missing))

        has_objc = any(
            d.objc_srcs(t)
            for d in self.descs.values()
            for t in d.targets
        )
        rules_cc_loads = ('"cc_library", "objc_library"' if has_objc
                          else '"cc_library"')

        # Include dirs: common repo dirs + shared gen/angle + per-platform
        # gen/<platform>/angle for ANGLEShaderProgramVersion.h.
        per_plat_includes = {
            p: sorted(set(self.descs[p].include_dirs())
                      | {"gen", "gen/angle",
                         "gen/%s" % p, "gen/%s/angle" % p})
            for p in self.platforms
        }
        includes_expr = merge_list_expr(per_plat_includes, self.platforms, 4)

        if len(self.platforms) == 1:
            p0 = self.platforms[0]
            pv_hdrs = " + [%s]" % starlark_string(
                "gen/%s/angle/ANGLEShaderProgramVersion.h" % p0)
        else:
            pv_branches = [
                (PLATFORMS[p]["config_setting"],
                 ["gen/%s/angle/ANGLEShaderProgramVersion.h" % p])
                for p in self.platforms
            ]
            pv_hdrs = " + " + starlark_select(pv_branches, 4)

        roots = self.descs[self.platforms[0]].roots
        gles_drivers_per_plat = {
            p: [":" + self.descs[p].shlib_name(r) for r in roots]
            for p in self.platforms
        }
        gles_drivers_expr = merge_list_expr(
            gles_drivers_per_plat, self.platforms, 4)

        zlib_defines_expr = self._defines_expr(
            {p: [bazel_define(x) for x in self.descs[p].defines(zlib)]
             for p in self.platforms},
            self.platforms, 4, define_groups)
        vma_defines_expr = self._defines_expr(
            {p: [bazel_define(x) for x in self.descs[p].defines(vma)]
             for p in self.platforms},
            self.platforms, 4, define_groups)

        parts = [HEADER.format(
            commit=commit,
            config=config,
            rules_cc_loads=rules_cc_loads,
            compatible_with=self._compatible_with_expr(
                self.platforms, 0, use_global=False),
            copts=merge_list_expr(common_copts, self.platforms, 0,
                                  preserve_order=True),
            cxxopts=merge_list_expr(common_cxxopts, self.platforms, 0,
                                    preserve_order=True),
            conlyopts=merge_list_expr(common_conlyopts, self.platforms, 0,
                                      preserve_order=True),
            shared_constants=shared_constants,
            includes=includes_expr,
            header_globs=starlark_list(header_globs(angle_root), 8),
            program_version_hdrs=pv_hdrs,
            zlib_copts=self._opts_expr(
                {p: self.descs[p].copts(zlib) for p in self.platforms},
                common_copts, "_COPTS", self.platforms, 4),
            zlib_cxxopts=self._opts_expr(
                {p: self.descs[p].cxxopts(zlib) for p in self.platforms},
                common_cxxopts, "_CXXOPTS", self.platforms, 4),
            zlib_defines=zlib_defines_expr,
            vma_copts=self._opts_expr(
                {p: self.descs[p].copts(vma) for p in self.platforms},
                common_copts, "_COPTS", self.platforms, 4),
            vma_cxxopts=self._opts_expr(
                {p: self.descs[p].cxxopts(vma) for p in self.platforms},
                common_cxxopts, "_CXXOPTS", self.platforms, 4),
            vma_defines=vma_defines_expr,
            fetched_srcs=starlark_list(
                ["@%s//file" % name for name in FETCHED_FILES], 4),
            fetched_outs=starlark_list(
                [fetched_path(name) for name in FETCHED_FILES], 4),
            fetched_cmds=starlark_list(decode_commands(), 4),
            gles_drivers_srcs=gles_drivers_expr,
        )]

        for label in self.all_targets:
            platforms = self._platforms_for(label)
            kinds = {self.descs[p].desc[label]["type"] for p in platforms}
            if len(kinds) != 1:
                sys.exit("%s has different GN types across platforms: %s"
                         % (label, kinds))
            kind = next(iter(kinds))
            if kind == "action":
                continue

            if kind == "shared_library":
                self._emit_shared_library(parts, label, platforms,
                                          common_copts, common_cxxopts,
                                          common_conlyopts, define_groups,
                                          shlib_linkopts)
            elif kind in ("source_set", "static_library", "group"):
                self._emit_objc_helpers(parts, label, platforms, objc_copts)
                self._emit_cc_library(parts, label, kind, platforms,
                                      common_copts, common_cxxopts,
                                      common_conlyopts, define_groups,
                                      common_linkopts)
            else:
                sys.exit("%s has the GN type %s, which this script does not "
                         "translate." % (label, kind))

        return "\n".join(parts)

    def _emit_objc_helpers(self, parts, label, platforms, objc_copts):
        for p in platforms:
            d = self.descs[p]
            objc_srcs = d.objc_srcs(label)
            if not objc_srcs:
                continue
            defines = d.defines(label)
            for define in defines:
                if any(ch in define for ch in ('"', "'", " ", "\t")):
                    sys.exit("[%s] %s has define %r with quotes/whitespace on "
                             "an objc_library target" % (p, label, define))
            copts = d.objccopts(label) + ["-D" + define for define in defines]
            if p in objc_copts:
                name, common = objc_copts[p]
                common_set = set(common)
                extra = [x for x in copts if x not in common_set]
                copts_expr = ("%s + %s" % (name, starlark_list(extra, 4))
                              if extra else name)
            else:
                copts_expr = starlark_list(copts, 4)
            srcs_attr = "srcs" if d.objc_uses_arc(label) else "non_arc_srcs"
            attrs = [
                ("name", starlark_string(target_name(label) + "_objc")),
                (srcs_attr, starlark_list(objc_srcs, 4)),
                ("copts", copts_expr),
                ("sdk_frameworks", starlark_list(d.sdk_frameworks(label), 4)),
                ("target_compatible_with",
                 starlark_list(PLATFORMS[p]["compatible_with"], 4)),
                ("deps", starlark_list(d.base_deps(label), 4)),
                ("alwayslink", "True"),
            ]
            body = "".join("    %s = %s,\n" % kv for kv in attrs)
            parts.append(
                "# %s (Objective-C++ sources on %s)\nobjc_library(\n%s)\n"
                % (label, p, body))

    def _emit_cc_library(self, parts, label, kind, platforms,
                         common_copts, common_cxxopts, common_conlyopts,
                         define_groups, common_linkopts):
        per_plat_srcs = {p: self.descs[p].cc_srcs(label) for p in platforms}
        has_any_srcs = any(per_plat_srcs.values())
        attrs = [("name", starlark_string(target_name(label)))]
        if has_any_srcs:
            attrs.append(("srcs", merge_list_expr(per_plat_srcs, platforms, 4)))
            has_c = any(s.endswith(".c")
                        for srcs in per_plat_srcs.values() for s in srcs)
            has_cxx = any(not s.endswith(".c")
                          for srcs in per_plat_srcs.values() for s in srcs)
            attrs.append(("copts", self._opts_expr(
                {p: self.descs[p].copts(label) for p in platforms},
                common_copts, "_COPTS", platforms, 4)))
            if has_c:
                attrs.append(("conlyopts", self._opts_expr(
                    {p: self.descs[p].conlyopts(label) for p in platforms},
                    common_conlyopts, "_CONLYOPTS", platforms, 4)))
            if has_cxx:
                attrs.append(("cxxopts", self._opts_expr(
                    {p: self.descs[p].cxxopts(label) for p in platforms},
                    common_cxxopts, "_CXXOPTS", platforms, 4)))
            per_plat_defs = {
                p: [bazel_define(x) for x in self.descs[p].defines(label)]
                for p in platforms
            }
            if any(per_plat_defs.values()):
                attrs.append(("local_defines", self._defines_expr(
                    per_plat_defs, platforms, 4, define_groups)))

        per_plat_linkopts = {p: self.descs[p].linkopts(label) for p in platforms}
        if any(per_plat_linkopts.values()):
            attrs.append(("linkopts", self._linkopts_expr(
                per_plat_linkopts, platforms, 4, common_linkopts)))

        attrs.append(("target_compatible_with",
                      self._compatible_with_expr(platforms, 4)))
        if kind == "source_set" and has_any_srcs:
            # A GN source_set hands its objects to whatever links it,
            # used or not.
            attrs.append(("alwayslink", "True"))
        per_plat_deps = {p: self.descs[p].deps(label) for p in platforms}
        attrs.append(("deps", merge_list_expr(per_plat_deps, platforms, 4)))
        body = "".join("    %s = %s,\n" % kv for kv in attrs)
        parts.append("# %s (%s)\ncc_library(\n%s)\n" % (label, kind, body))

    def _emit_shared_library(self, parts, label, platforms,
                             common_copts, common_cxxopts, common_conlyopts,
                             define_groups, shlib_linkopts):
        const_prefix = "_" + target_name(label).upper()
        shared_srcs_name = None
        shared_defs_name = None
        shared_defs_rem = None
        if len(platforms) >= MIN_FACTORED_USERS:
            per_plat_srcs = [self.descs[p].cc_srcs(label) for p in platforms]
            if (len(per_plat_srcs[0]) >= MIN_FACTORED_USERS
                    and all(s == per_plat_srcs[0] for s in per_plat_srcs)):
                shared_srcs_name = const_prefix + "_SRCS"
                parts.append("%s = %s\n" % (
                    shared_srcs_name, starlark_list(per_plat_srcs[0], 0)))

            per_plat_defs = {
                p: [bazel_define(x) for x in self.descs[p].defines(label)]
                for p in platforms
            }
            prefix, rem = self._strip_define_groups(
                per_plat_defs, platforms, define_groups)
            shared_extra = sorted(
                set.intersection(*(set(rem[p]) for p in platforms)))
            if len(shared_extra) >= MIN_FACTORED_USERS:
                shared_defs_name = const_prefix + "_DEFINES"
                terms = list(prefix) + [starlark_list(shared_extra, 0)]
                parts.append("%s = %s\n" % (
                    shared_defs_name, " + ".join(terms)))
                shared_defs_rem = {
                    p: sorted(set(rem[p]) - set(shared_extra))
                    for p in platforms
                }

        for p in platforms:
            d = self.descs[p]
            srcs = d.cc_srcs(label)
            file_name = d.shlib_name(label)
            attrs = [("name", starlark_string(file_name))]
            if srcs:
                attrs.append(("srcs", shared_srcs_name or starlark_list(srcs, 4)))
                has_c = any(s.endswith(".c") for s in srcs)
                has_cxx = any(not s.endswith(".c") for s in srcs)
                attrs.append(("copts", self._opts_expr(
                    {p: d.copts(label)}, common_copts, "_COPTS", [p], 4)))
                if has_c:
                    attrs.append(("conlyopts", self._opts_expr(
                        {p: d.conlyopts(label)}, common_conlyopts,
                        "_CONLYOPTS", [p], 4)))
                if has_cxx:
                    attrs.append(("cxxopts", self._opts_expr(
                        {p: d.cxxopts(label)}, common_cxxopts,
                        "_CXXOPTS", [p], 4)))
                if shared_defs_name is not None:
                    extra = shared_defs_rem[p]
                    expr = ("%s + %s" % (shared_defs_name, starlark_list(extra, 4))
                            if extra else shared_defs_name)
                    attrs.append(("local_defines", expr))
                else:
                    defines = [bazel_define(x) for x in d.defines(label)]
                    if defines:
                        attrs.append(("local_defines", self._defines_expr(
                            {p: defines}, [p], 4, define_groups)))
            linkopts = d.linkopts(label)
            if linkopts:
                wl_flags = [x for x in linkopts if x.startswith("-Wl,")]
                libs = [x for x in linkopts if not x.startswith("-Wl,")]
                if shlib_linkopts[p] and shlib_linkopts[p] <= set(libs):
                    extra_libs = [x for x in libs if x not in shlib_linkopts[p]]
                    terms = []
                    if wl_flags:
                        terms.append(starlark_list(wl_flags, 4))
                    terms.append("_SHLIB_LINKOPTS")
                    if extra_libs:
                        terms.append(starlark_list(extra_libs, 4))
                    attrs.append(("linkopts", " + ".join(terms)))
                else:
                    attrs.append(("linkopts", starlark_list(linkopts, 4)))
            attrs.append(("target_compatible_with",
                          starlark_list(PLATFORMS[p]["compatible_with"], 4)))
            attrs.append(("visibility", '["//visibility:public"]'))
            attrs.append(("win_def_file", starlark_string(DEF_FILES[label])))
            attrs.append(("deps", starlark_list(d.deps(label), 4)))
            body = "".join("    %s = %s,\n" % kv for kv in attrs)
            parts.append("# %s (shared_library, %s)\ncc_exported_shared_library(\n%s)\n"
                         % (label, p, body))

        # Keep the GN target name usable as a platform-independent label.
        # alias() inherits target_compatible_with from its actual target, so
        # the default branch points at the first platform's library to stay
        # loadable (and cleanly marked incompatible) on unsupported platforms.
        if len(platforms) == 1:
            p0 = platforms[0]
            actual = starlark_string(":" + self.descs[p0].shlib_name(label))
        else:
            lines = ["select({"]
            for p in platforms:
                lines.append("        %s: %s," % (
                    starlark_string(PLATFORMS[p]["config_setting"]),
                    starlark_string(":" + self.descs[p].shlib_name(label))))
            lines.append('        "//conditions:default": %s,' % (
                starlark_string(":" + self.descs[platforms[0]].shlib_name(label))))
            lines.append("    })")
            actual = "\n".join(lines)
        parts.append(
            "alias(\n    name = %s,\n    actual = %s,\n"
            '    visibility = ["//visibility:public"],\n)\n'
            % (starlark_string(target_name(label)), actual))


def program_version_header(desc, gn_out, angle_root):
    """Same hash as src/program_serialize_data_version.py.

    That script hashes the name and the content of each input, with the
    names as GN passes them: relative to the build directory.
    """
    depth = len([p for p in gn_out.strip("/").split("/") if p])
    prefix = "../" * depth
    md5 = hashlib.md5()
    for gn_path in desc["//:angle_program_version_id"]["inputs"]:
        rel = repo_path(gn_path)
        md5.update((prefix + rel).encode("utf-8"))
        with open(os.path.join(angle_root, rel), encoding="utf-8") as f:
            md5.update(f.read().encode())
    return ('#define ANGLE_PROGRAM_VERSION "%s"\n'
            "#define ANGLE_PROGRAM_VERSION_HASH_SIZE %d\n"
            % (md5.hexdigest(), md5.digest_size))


def commit_header(commit, commit_date, commit_position):
    """Same layout as src/commit_id.py, which needs a git checkout."""
    return ('#define ANGLE_COMMIT_HASH "%s"\n'
            "#define ANGLE_COMMIT_HASH_SIZE 12\n"
            '#define ANGLE_COMMIT_DATE "%s"\n'
            "#define ANGLE_COMMIT_POSITION %d\n"
            % (commit[:12], commit_date, commit_position))


def translation(d, angle_root):
    """Everything the overlay takes from one platform description."""
    out = {
        "angle_headers": {
            "includes": d.include_dirs(),
            "program version": program_version_header(
                d.desc, d.gn_out, angle_root).splitlines()[0],
        },
    }
    for label in d.targets + d.chromium:
        entry = {
            "type": d.desc[label]["type"],
            "defines": d.defines(label),
            "copts": d.copts(label),
            "cxxopts": d.cxxopts(label),
            "conlyopts": d.conlyopts(label),
        }
        if label in d.targets:
            entry.update({
                "srcs": d.cc_srcs(label),
                "objc srcs": d.objc_srcs(label),
                "deps": d.deps(label),
                "linkopts": d.linkopts(label),
                "frameworks": d.sdk_frameworks(label),
            })
        out[label] = entry
    return out


def check_parity(d, other, angle_root):
    """Stops unless other, d's platform on another CPU, gives d's rules."""
    ours, theirs = translation(d, angle_root), translation(other, angle_root)
    lines = []
    for label in sorted(set(ours) | set(theirs)):
        a, b = ours.get(label), theirs.get(label)
        if a is None or b is None:
            lines.append("  %s: only in %s" % (
                label, "--platform" if b is None else "--parity"))
            continue
        for key in sorted(k for k in a if a[k] != b[k]):
            x, y = a[key], b[key]
            if isinstance(x, list):
                x, y = ([v for v in x if v not in y],
                        [v for v in y if v not in x])
            lines.append("  %s %s:\n    only --platform: %s\n"
                         "    only --parity:   %s" % (label, key, x, y))
    if lines:
        sys.exit("[%s] the --parity description (%s) does not translate to "
                 "the same rules as the --platform one (%s):\n%s\nGive the "
                 "two their own entries in PLATFORMS, or make the script "
                 "treat the difference."
                 % (d.platform, other.gn_out, d.gn_out, "\n".join(lines)))


def update_overlay_hashes(source_json, overlay_dir):
    """Lists every file of the overlay, with its hash, in source.json."""
    overlay = {}
    for directory, _, names in os.walk(overlay_dir):
        for name in names:
            path = os.path.join(directory, name)
            with open(path, "rb") as f:
                digest = hashlib.sha256(f.read()).digest()
            key = os.path.relpath(path, overlay_dir).replace(os.sep, "/")
            overlay[key] = "sha256-" + base64.b64encode(digest).decode()
    with open(source_json) as f:
        source = json.load(f)
    source["overlay"] = dict(sorted(overlay.items()))
    with open(source_json, "w") as f:
        f.write(json.dumps(source, indent=4) + "\n")


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def parse_platform_arg(spec):
    """Parses '<platform>=<desc_path>' or '<platform>=<desc_path>=<gn_out>'."""
    parts = spec.split("=")
    if len(parts) not in (2, 3) or parts[0] not in PLATFORMS:
        sys.exit("invalid --platform %r: expected <platform>=<desc.json>"
                 "[=<gn_out>] with platform in %s"
                 % (spec, sorted(PLATFORMS)))
    platform = parts[0]
    desc_path = parts[1]
    gn_out = parts[2] if len(parts) == 3 else "//out/" + platform
    return platform, desc_path, gn_out


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--platform", action="append", required=True,
        help="platform configuration as <platform>=<desc.json>[=<//out/dir>] "
        "(repeatable; supported platforms: %s)" % ", ".join(PLATFORMS))
    parser.add_argument(
        "--parity", action="append", default=[],
        help="description of another CPU of a --platform, same syntax: it "
        "has to translate to the same rules (repeatable)")
    parser.add_argument("--angle-root", required=True,
                        help="the ANGLE source tree that gn desc was run in")
    parser.add_argument("--commit", required=True,
                        help="full hash of the ANGLE commit")
    parser.add_argument("--commit-date", required=True,
                        help="committer date: git show -s --format=%%ci")
    parser.add_argument("--commit-position", required=True, type=int,
                        help="number of commits: git rev-list --count "
                        "<commit>; ANGLE reports it as its version, 2.1.N")
    parser.add_argument("--config",
                        help="one line naming the GN configurations "
                        "(default: derived from --platform)")
    parser.add_argument("--root", action="append",
                        help="GN shared_library to translate (repeatable); "
                        "default //:libEGL and //:libGLESv2")
    parser.add_argument("--out", required=True,
                        help="overlay directory to write into")
    parser.add_argument("--module-bazel", action="append", default=[],
                        help="MODULE.bazel to write the http_file rules of "
                        "FETCHED_FILES into (repeatable: the module version "
                        "has one, its overlay has a copy)")
    parser.add_argument("--buildifier",
                        help="buildifier binary to format BUILD.bazel with")
    parser.add_argument("--source-json",
                        help="source.json of the module version: its "
                        '"overlay" entry is set to the hashes of all files '
                        "under --out")
    args = parser.parse_args()

    roots = args.root or ["//:libEGL", "//:libGLESv2"]
    platform_descs = {}
    for spec in args.platform:
        platform, desc_path, gn_out = parse_platform_arg(spec)
        if platform in platform_descs:
            sys.exit("duplicate --platform %s" % platform)
        with open(desc_path) as f:
            desc = json.load(f)
        platform_descs[platform] = PlatformDesc(platform, desc, gn_out, roots)
    for spec in args.parity:
        platform, desc_path, gn_out = parse_platform_arg(spec)
        if platform not in platform_descs:
            sys.exit("--parity %s has no --platform %s to compare with."
                     % (spec, platform))
        with open(desc_path) as f:
            desc = json.load(f)
        check_parity(platform_descs[platform],
                     PlatformDesc(platform, desc, gn_out, roots),
                     args.angle_root)
        print("[%s] %s translates to the same rules" % (platform, gn_out))

    gen = MultiPlatformGenerator(platform_descs)
    config_text = args.config or (
        ", ".join(PLATFORMS[p]["description"] for p in gen.platforms)
        + " release, Vulkan only")

    # Remove stale single-platform program version header if present.
    legacy_pv = os.path.join(args.out, "gen/angle/ANGLEShaderProgramVersion.h")
    if os.path.isfile(legacy_pv):
        os.remove(legacy_pv)

    write(os.path.join(args.out, "BUILD.bazel"),
          gen.build_file(args.commit, config_text, args.angle_root))
    write(os.path.join(args.out, GENERATED_HEADERS["//:angle_commit_id"]),
          commit_header(args.commit, args.commit_date, args.commit_position))
    for p in gen.platforms:
        d = platform_descs[p]
        pv_rel = GENERATED_HEADERS["//:angle_program_version_id"].format(
            platform=p)
        write(os.path.join(args.out, pv_rel),
              program_version_header(d.desc, d.gn_out, args.angle_root))
    write(os.path.join(args.out, VMA_SOURCE_PATH), VMA_SOURCE)

    if args.module_bazel:
        rules = http_file_rules(args.angle_root)
        for path in args.module_bazel:
            update_module_bazel(path, rules)
    if args.buildifier:
        subprocess.run([args.buildifier, os.path.join(args.out, "BUILD.bazel")],
                       check=True)
    if args.source_json:
        update_overlay_hashes(args.source_json, args.out)

    for p in gen.platforms:
        d = platform_descs[p]
        print("[%s] wrote %d ANGLE targets" % (p, len(d.targets)))
        print("[%s] dropped %d distinct defines and %d distinct compiler flags"
              % (p, len(d.dropped_defines), len(d.dropped_cflags)))


if __name__ == "__main__":
    main()
