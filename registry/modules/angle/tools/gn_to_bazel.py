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
`gn desc <out> "//*" --format=json` prints for one build configuration
and writes, for the shared libraries named by --root and everything they
depend on inside ANGLE:

  <out>/BUILD.bazel                           one rule per GN target
  <out>/gen/angle/angle_commit.h              what //:angle_commit_id makes
  <out>/gen/angle/ANGLEShaderProgramVersion.h what
                                              //:angle_program_version_id makes
  <out>/third_party/vulkan_memory_allocator/vma.cpp
                                              see VMA_SOURCE

and, in each --module-bazel file, the http_file rules for FETCHED_FILES.

Sources, defines and dependencies are taken from GN as they are. Compiler
flags are reduced to the ones in KEPT_CFLAGS*, and dependencies on targets
outside ANGLE are replaced through EXTERNAL_DEPS. A dependency that is in
neither ANGLE nor that table stops the script, so that a new ANGLE revision
cannot pull in something unnoticed.

The approach follows ANGLE's own scripts/generate_android_bp.py, which
writes Android.bp from the same `gn desc` JSON.
"""

import argparse
import base64
import collections
import hashlib
import json
import os
import subprocess
import sys

COMPILED_EXTENSIONS = (".c", ".cc", ".cpp")
HEADER_EXTENSIONS = (".h", ".inc")

# Directories of the source tree whose headers the libraries may include.
HEADER_ROOTS = ("include", "src")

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
    # A copy of the Vulkan loader to place next to the libraries. ANGLE opens
    # libvulkan.so through the library search path, and the emulator ships
    # its own loader.
    "//third_party/vulkan-loader/src:libvulkan": [],
}

# GN actions whose outputs this script writes itself (label -> output).
GENERATED_HEADERS = {
    "//:angle_commit_id": "gen/angle/angle_commit.h",
    "//:angle_program_version_id": "gen/angle/ANGLEShaderProgramVersion.h",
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

# Defines that describe Chromium's toolchain or C library, not ANGLE.
DROPPED_DEFINE_PREFIXES = (
    "CR_LIBCXX_REVISION=",
    "DYNAMIC_ANNOTATIONS_ENABLED=",
    "NVALGRIND",
    "_FILE_OFFSET_BITS=",
    "_FORTIFY_SOURCE=",
    "_GNU_SOURCE",
    "_LARGEFILE64_SOURCE",
    "_LARGEFILE_SOURCE",
    "_LIBCPP_",
    "_LIBCXXABI_",
    "__STDC_CONSTANT_MACROS",
    "__STDC_FORMAT_MACROS",
)

# The only compiler flags taken over from GN: the ones that select the
# language or the instruction set, or change what the code means. Everything
# else GN lists belongs to Chromium's toolchain (warnings, hardening, debug
# info, optimization level) and is left to the Bazel toolchain.
KEPT_CFLAGS = (
    "-ffp-contract=off",
    "-fno-delete-null-pointer-checks",
    "-fno-math-errno",
    "-fno-strict-aliasing",
    "-fno-strict-overflow",
    "-fvisibility=hidden",
    "-msse3",
)
KEPT_CFLAGS_CC = (
    "-fno-exceptions",
    "-fno-rtti",
    "-fvisibility-inlines-hidden",
    "-std=c++20",
)
KEPT_CFLAGS_C = ("-std=c11",)

# Linker options of every shared library that GN's targets do not list: the
# soname, which GN's toolchain sets in its link rule, and a run path. ANGLE
# opens libvulkan.so by its bare name; with $ORIGIN a loader that is placed
# next to the libraries is found before the system's. "$$" is how a BUILD
# file spells "$".
SHARED_LIBRARY_LINKOPTS = (
    "-Wl,-soname,{file}",
    "-Wl,-rpath,$$ORIGIN",
)

# Added to every rule: ANGLE's warning flags are tuned to Chromium's compiler
# and are not taken over, so warnings are turned off for this third-party
# code.
EXTRA_COPTS = ("-w",)

HEADER = '''\
# Generated by gn_to_bazel.py from `gn desc` of ANGLE {commit}
# ({config}). Do not edit: change the script or its arguments and run it
# again, see README.md of the angle registry module.

load("@goldfish_build//rules:symbol_exports.bzl", "cc_exported_shared_library")
load("@rules_cc//cc:defs.bzl", "cc_library")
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

# The GN configuration this file was generated from.
_COMPATIBLE_WITH = {compatible_with}

_COPTS = {copts}

_CXXOPTS = {cxxopts}

_CONLYOPTS = {conlyopts}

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
    ),
)

# Chromium's zlib wrapper (third_party/zlib/google in a Chromium checkout),
# built against the zlib module. MODULE.bazel downloads its files as Gitiles
# serves single files: in base64.
genrule(
    name = "chromium_zlib_wrapper",
    srcs = {fetched_srcs},
    outs = {fetched_outs},
    cmd = " && ".join({fetched_cmds}),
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

# libEGL.so loads libGLESv2.so from its own directory, so the two belong
# together.
filegroup(
    name = "gles_drivers",
    srcs = [
        ":libEGL.so",
        ":libGLESv2.so",
    ],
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


def header_globs(angle_root):
    """Header glob patterns. Bazel rejects a pattern that matches nothing."""
    patterns = [os.path.dirname(path) + "/*.h"
                for path in sorted(GENERATED_HEADERS.values())]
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


class Generator:

    def __init__(self, desc, gn_out, roots):
        self.desc = desc
        self.gn_out = gn_out.rstrip("/") + "/"  # e.g. "//out/bazel/"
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
                        "%s depends on %s, which is outside ANGLE and not in "
                        "EXTERNAL_DEPS. Add it there (mapped to a Bazel "
                        "label, or to [] if the Bazel toolchain already "
                        "provides it) and run again." % (parent, label))
                if label in CHROMIUM_TARGETS and label not in self.chromium:
                    self.chromium.append(label)
                return
            seen.add(label)
            target = self.desc[label]
            if target["type"] == "action" and label not in GENERATED_HEADERS:
                sys.exit(
                    "%s depends on the action %s, which this script does not "
                    "know how to reproduce. Add its output to "
                    "GENERATED_HEADERS and write it in main()."
                    % (parent, label))
            for dep in target.get("deps", []):
                walk(dep, label)
            self.targets.append(label)

        for root in self.roots:
            if root not in self.desc:
                sys.exit("--root %s is not in the gn desc output." % root)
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
                sys.exit("%s changed in this ANGLE revision:\n  GN reports %s"
                         "\n  expected  %s\nUpdate CHROMIUM_TARGETS, its rule "
                         "in HEADER, and FETCHED_FILES or VMA_SOURCE."
                         % (label, got, expected))
        names = collections.Counter(
            [target_name(t) for t in self.targets] +
            [target_name(t) for t in self.chromium])
        clashes = sorted(n for n, c in names.items() if c > 1)
        if clashes:
            sys.exit("GN targets in different directories share a name, "
                     "which one Bazel package cannot hold: %s" % clashes)

    # -- per-target pieces ---------------------------------------------------

    def rule_name(self, label):
        target = self.desc[label]
        if target["type"] == "shared_library":
            return target.get("output_name", target_name(label)) + ".so"
        return target_name(label)

    def srcs(self, label):
        out = []
        for src in self.desc[label].get("sources", []):
            if src.startswith(self.gn_out):
                sys.exit("%s compiles the generated file %s; only generated "
                         "headers are supported." % (label, src))
            ext = os.path.splitext(src)[1]
            if ext in COMPILED_EXTENSIONS:
                out.append(repo_path(src))
            elif ext not in HEADER_EXTENSIONS and not src.endswith(".def"):
                sys.exit("%s lists %s: add the extension to the header glob "
                         "or to COMPILED_EXTENSIONS." % (label, src))
        return sorted(out)

    def defines(self, label):
        out = []
        for define in self.desc[label].get("defines", []):
            if define.startswith(DROPPED_DEFINE_PREFIXES):
                self.dropped_defines[define] += 1
            else:
                out.append(define)
        return sorted(set(out))

    def _kept(self, label, key, kept):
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

    def deps(self, label):
        out = {":angle_headers"}
        for dep in self.desc[label].get("deps", []):
            if not is_angle_label(dep):
                out.update(EXTERNAL_DEPS[dep])
            elif dep in GENERATED_HEADERS:
                continue  # the header is part of :angle_headers
            elif self.desc[dep]["type"] == "shared_library":
                continue  # loaded at run time, not linked in
            else:
                out.add(":" + self.rule_name(dep))
        return sorted(out)

    def linkopts(self, label):
        out = set()
        for lib in self.desc[label].get("libs", []):
            if "/" in lib:
                continue  # Chromium's compiler runtime, by absolute path
            out.add("-l" + lib)
        out = sorted(out)
        if self.desc[label]["type"] == "shared_library":
            out = [option.format(file=self.rule_name(label))
                   for option in SHARED_LIBRARY_LINKOPTS] + out
        return out

    def include_dirs(self):
        """ANGLE's own include directories, as paths in the Bazel repo."""
        out = set()
        for label in self.targets:
            for inc in self.desc[label].get("include_dirs", []):
                if inc.startswith(self.gn_out):
                    out.add(inc[len(self.gn_out):].strip("/"))
                elif is_angle_label(inc):
                    out.add(repo_path(inc).strip("/") or ".")
        return sorted(out)

    # -- output --------------------------------------------------------------

    def _common(self, getter, labels):
        values = collections.Counter(
            tuple(getter(label)) for label in labels if getter(label))
        return list(values.most_common(1)[0][0]) if values else []

    def build_file(self, commit, config, compatible_with, angle_root):
        compiled = [t for t in self.targets if self.srcs(t)]
        cxx = [t for t in compiled
               if any(not s.endswith(".c") for s in self.srcs(t))]
        c_only = [t for t in compiled
                  if any(s.endswith(".c") for s in self.srcs(t))]
        common_copts = self._common(self.copts, compiled)
        common_cxxopts = self._common(self.cxxopts, cxx)
        common_conlyopts = self._common(self.conlyopts, c_only)

        def opts(values, common, name, indent):
            if values == common:
                return name
            return starlark_list(values, indent)

        zlib, vma = ZLIB_WRAPPER_LABEL, VMA_LABEL
        missing = [t for t in (zlib, vma) if t not in self.chromium]
        if missing:
            sys.exit("HEADER has rules for %s, which nothing depends on any "
                     "more: remove them." % missing)

        def define_list(label):
            return starlark_list(
                [bazel_define(d) for d in self.defines(label)], 4)

        parts = [HEADER.format(
            commit=commit,
            config=config,
            compatible_with=starlark_list(compatible_with, 0),
            copts=starlark_list(common_copts, 0),
            cxxopts=starlark_list(common_cxxopts, 0),
            conlyopts=starlark_list(common_conlyopts, 0),
            includes=starlark_list(self.include_dirs(), 4),
            header_globs=starlark_list(header_globs(angle_root), 8),
            zlib_copts=opts(self.copts(zlib), common_copts, "_COPTS", 4),
            zlib_cxxopts=opts(self.cxxopts(zlib), common_cxxopts,
                              "_CXXOPTS", 4),
            zlib_defines=define_list(zlib),
            vma_copts=opts(self.copts(vma), common_copts, "_COPTS", 4),
            vma_cxxopts=opts(self.cxxopts(vma), common_cxxopts,
                             "_CXXOPTS", 4),
            vma_defines=define_list(vma),
            fetched_srcs=starlark_list(
                ["@%s//file" % name for name in FETCHED_FILES], 4),
            fetched_outs=starlark_list(
                [fetched_path(name) for name in FETCHED_FILES], 4),
            fetched_cmds=starlark_list(
                ["base64 -d $(execpath @%s//file) > $(execpath %s)"
                 % (name, fetched_path(name)) for name in FETCHED_FILES], 4),
        )]
        for label in sorted(self.targets):
            target = self.desc[label]
            kind = target["type"]
            if kind == "action":
                continue
            srcs = self.srcs(label)
            attrs = [("name", starlark_string(self.rule_name(label)))]
            if srcs:
                attrs.append(("srcs", starlark_list(srcs, 4)))
                has_c = any(s.endswith(".c") for s in srcs)
                has_cxx = any(not s.endswith(".c") for s in srcs)
                attrs.append(("copts", opts(self.copts(label), common_copts,
                                            "_COPTS", 4)))
                if has_c:
                    attrs.append(("conlyopts", opts(
                        self.conlyopts(label), common_conlyopts,
                        "_CONLYOPTS", 4)))
                if has_cxx:
                    attrs.append(("cxxopts", opts(
                        self.cxxopts(label), common_cxxopts, "_CXXOPTS", 4)))
                defines = [bazel_define(d) for d in self.defines(label)]
                if defines:
                    attrs.append(("local_defines", starlark_list(defines, 4)))
            linkopts = self.linkopts(label)
            if linkopts:
                attrs.append(("linkopts", starlark_list(linkopts, 4)))
            attrs.append(("target_compatible_with", "_COMPATIBLE_WITH"))
            if kind == "shared_library":
                rule = "cc_exported_shared_library"
                attrs.append(("visibility", '["//visibility:public"]'))
                attrs.append(("win_def_file",
                              starlark_string(DEF_FILES[label])))
            elif kind in ("source_set", "static_library", "group"):
                rule = "cc_library"
                if kind == "source_set" and srcs:
                    # A GN source_set hands its objects to whatever links it,
                    # used or not.
                    attrs.append(("alwayslink", "True"))
            else:
                sys.exit("%s has the GN type %s, which this script does not "
                         "translate." % (label, kind))
            attrs.append(("deps", starlark_list(self.deps(label), 4)))
            body = "".join("    %s = %s,\n" % kv for kv in attrs)
            parts.append("# %s (%s)\n%s(\n%s)\n" % (label, kind, rule, body))
            if kind == "shared_library":
                # The rule is named after the file it makes; the GN name
                # stays usable as a label.
                parts.append(
                    "alias(\n    name = %s,\n    actual = %s,\n"
                    '    visibility = ["//visibility:public"],\n)\n'
                    % (starlark_string(target_name(label)),
                       starlark_string(":" + self.rule_name(label))))
        return "\n".join(parts)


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


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--desc", required=True,
                        help='output of `gn desc <out> "//*" --format=json`')
    parser.add_argument("--gn-out", default="//out/bazel",
                        help="the GN build directory, as a GN path")
    parser.add_argument("--angle-root", required=True,
                        help="the ANGLE source tree that gn desc was run in")
    parser.add_argument("--commit", required=True,
                        help="full hash of the ANGLE commit")
    parser.add_argument("--commit-date", required=True,
                        help="committer date: git show -s --format=%%ci")
    parser.add_argument("--commit-position", required=True, type=int,
                        help="number of commits: git rev-list --count "
                        "<commit>; ANGLE reports it as its version, 2.1.N")
    parser.add_argument("--config", default="Linux x64 release, Vulkan only",
                        help="one line naming the GN configuration")
    parser.add_argument("--compatible-with", nargs="+",
                        default=["@platforms//cpu:x86_64",
                                 "@platforms//os:linux"],
                        help="constraints the generated rules are limited to")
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

    with open(args.desc) as f:
        desc = json.load(f)
    roots = args.root or ["//:libEGL", "//:libGLESv2"]
    gen = Generator(desc, args.gn_out, roots)

    write(os.path.join(args.out, "BUILD.bazel"),
          gen.build_file(args.commit, args.config, args.compatible_with,
                         args.angle_root))
    write(os.path.join(args.out, GENERATED_HEADERS["//:angle_commit_id"]),
          commit_header(args.commit, args.commit_date, args.commit_position))
    write(os.path.join(args.out,
                       GENERATED_HEADERS["//:angle_program_version_id"]),
          program_version_header(desc, args.gn_out, args.angle_root))
    write(os.path.join(args.out, VMA_SOURCE_PATH), VMA_SOURCE)
    fetch_rules = http_file_rules(args.angle_root)
    for module_bazel in args.module_bazel:
        update_module_bazel(module_bazel, fetch_rules)
    if args.buildifier:
        subprocess.run([args.buildifier,
                        os.path.join(args.out, "BUILD.bazel")], check=True)
    if args.source_json:
        update_overlay_hashes(args.source_json, args.out)

    rules = [t for t in gen.targets if desc[t]["type"] != "action"]
    files = sum(len(gen.srcs(t)) for t in gen.targets)
    print("%d rules, %d compiled files" % (len(rules), files))
    print("defines dropped: %s" % ", ".join(sorted(gen.dropped_defines)))
    print("compiler flags dropped: %d distinct (kept: %s)" % (
        len(gen.dropped_cflags),
        " ".join(KEPT_CFLAGS + KEPT_CFLAGS_CC + KEPT_CFLAGS_C)))


if __name__ == "__main__":
    main()
