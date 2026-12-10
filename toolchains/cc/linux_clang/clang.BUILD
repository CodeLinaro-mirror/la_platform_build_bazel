load("@bazel_skylib//rules:copy_file.bzl", "copy_file")
load("@bazel_tools//tools/build_defs/cc:action_names.bzl", "ACTION_NAMES")
load("@goldfish_build//rules:simple_toolchain.bzl", "simple_toolchain")
load(
    "@goldfish_build//toolchains/cc:actions.bzl",
    "ARCHIVER_ACTIONS",
    "ASSEMBLE_ACTIONS",
    "CPP_COMPILE_ACTIONS",
    "C_COMPILE_ACTIONS",
    "LINK_ACTIONS",
    "LTO_BACKEND_ACTIONS",
    "LTO_INDEX_ACTIONS",
    "OBJC_COMPILE_ACTIONS",
)
load(
    "@goldfish_build//toolchains/cc:rules.bzl",
    "cc_tool",
    "cc_toolchain_import",
)
load("@goldfish_build//toolchains/cc/linux_clang:libcxx.bzl", "libcxx_from_source")

package(default_visibility = ["@toolchain_hub//:__subpackages__"])

exports_files(["clang_source_info.md"])

filegroup(
    name = "llvm_cov",
    srcs = ["bin/llvm-cov"],
    visibility = ["//visibility:public"],
)

filegroup(
    name = "llvm_profdata",
    srcs = ["bin/llvm-profdata"],
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "llvm-cov",
    applied_actions = [
        "gcov",
        "llvm-cov",
    ],
    tool = ":bin/llvm-cov",
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "llvm-profdata",
    applied_actions = ["llvm-profdata"],
    tool = ":bin/llvm-profdata",
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "clang",
    applied_actions = C_COMPILE_ACTIONS + OBJC_COMPILE_ACTIONS + CPP_COMPILE_ACTIONS + ASSEMBLE_ACTIONS + LINK_ACTIONS + LTO_BACKEND_ACTIONS + LTO_INDEX_ACTIONS,
    runfiles = glob(
        [
            "bin/clang*",
            "bin/*lld",
            "lib/libxml2.so*",
        ],
        exclude = [
            "bin/clang++*",
            "bin/clang-check",
            "bin/clang-scan-deps",
            "bin/clangd",
            "bin/*clang-format",
            "bin/clang-tidy*",
        ],
    ),
    tool = ":bin/clang",
    visibility = ["//visibility:public"],
)

cc_tool(
    name = "archiver",
    applied_actions = ARCHIVER_ACTIONS,
    tool = ":bin/llvm-ar",
)

cc_tool(
    name = "strip",
    applied_actions = [ACTION_NAMES.strip],
    runfiles = [":bin/llvm-objcopy"],
    tool = ":bin/llvm-strip",
)

cc_tool(
    name = "clang-tidy",
    applied_actions = ["clang-tidy"],
    runfiles = glob(["bin/clang-tidy*"]),
    tool = ":bin/clang-tidy",
)

cc_toolchain_import(
    name = "libcxx",
    dynamic_mode_libs = [
        ":lib/x86_64-unknown-linux-gnu/libc++.so",
        ":lib/x86_64-unknown-linux-gnu/libc++abi.so",
    ],
    include_paths = [":include/c++/v1"],
    static_mode_libs = [
        ":lib/x86_64-unknown-linux-gnu/libc++.a",
        ":lib/x86_64-unknown-linux-gnu/libc++abi.a",
    ],
    support_files = glob(["include/c++/v1/**"]),
    visibility = ["//visibility:public"],
)

# libc++ and libc++abi with ThreadSanitizer instrumentation. TSAN does not see
# the synchronization inside the prebuilt libraries and reports data races
# that are not there, e.g. on the state shared by std::promise and std::future.
libcxx_from_source(
    name = "libcxx_tsan",
    hdrs = "@llvm_runtimes_src//:hdrs",
    archiver = ":archiver",
    clang = ":clang",
    copts = [
        "-fsanitize=thread",
        "-fno-omit-frame-pointer",
        "-gline-tables-only",
    ],
    libcxx_srcs = ["@llvm_runtimes_src//:libcxx_srcs"],
    libcxxabi_srcs = ["@llvm_runtimes_src//:libcxxabi_srcs"],
    libunwind = ":lib/x86_64-unknown-linux-gnu/libunwind.a",
    linkopts = ["-fsanitize=thread"],
    sysroot = "@gcc_lib//:sysroot",
    toolchain_imports = [
        ":libcxx",
        ":compiler_rt",
        "@gcc_lib//:start_libs",
        "@gcc_lib//:libs",
    ],
    visibility = ["//visibility:public"],
)

cc_toolchain_import(
    name = "compiler_hdrs",
    include_paths = glob(
        ["lib/clang/*/include"],
        exclude_directories = 0,
    ),
    support_files = glob([
        "lib/clang/*/include/**",
        "lib/clang/*/share/**",
    ]),
    visibility = ["//visibility:public"],
)

cc_toolchain_import(
    name = "compiler_rt",
    lib_search_paths = glob(
        ["lib/clang/*/lib/x86_64-unknown-linux-gnu"],
        exclude_directories = 0,
    ),
    support_files = glob(["lib/clang/*/lib/x86_64-unknown-linux-gnu/*"]),
    visibility = ["//visibility:public"],
    deps = [":compiler_hdrs"],
)

copy_file(
    name = "libunwind_as_libgcc",
    src = ":lib/x86_64-unknown-linux-gnu/libunwind.a",
    out = "lib_patch/x86_64-unknown-linux-gnu/libgcc_s.a",
    visibility = ["//visibility:private"],
)

cc_toolchain_import(
    name = "libunwind",
    libs = [
        ":lib/x86_64-unknown-linux-gnu/libunwind.a",
        ":libunwind_as_libgcc",
    ],
    visibility = ["//visibility:public"],
)

simple_toolchain(
    name = "objcopy",
    executable = ":bin/llvm-objcopy",
)

filegroup(
    name = "other_binaries",
    srcs = [
        "bin/llvm-ar",
        "bin/llvm-nm",
        "bin/llvm-objcopy",
        "bin/llvm-objdump",
        "bin/llvm-ranlib",
        "bin/llvm-strings",
        "bin/llvm-strip",
    ],
    visibility = ["//visibility:public"],
)
