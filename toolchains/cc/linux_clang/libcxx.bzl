"""Builds libc++ and libc++abi from source for the Linux x64 clang toolchain."""

load("//toolchains/cc:features_common.bzl", "toolchain_import_configs", "toolchain_import_files")
load("//toolchains/cc:rules.bzl", "CcToolInfo", "CcToolchainImportInfo", "SysrootInfo")

_TARGET_FLAG = "--target=x86_64-unknown-linux-gnu"

# The flags below are the ones the prebuilt libraries are built with (see
# base_builders.py in toolchain/llvm_android and the CMake files of the
# runtimes), so that only the flags in `copts` make a difference.
_COPTS = [
    _TARGET_FLAG,
    "-nostdinc++",
    "-fPIC",
    "-O2",
    "-fstrict-aliasing",
    "-fsized-deallocation",
    "-faligned-allocation",
    "-D_LIBCPP_BUILDING_LIBRARY",
    "-w",
    # Keep timestamps and sandbox paths out of the compiled objects.
    "-Wno-builtin-macro-redefined",
    '-D__DATE__="redacted"',
    '-D__TIMESTAMP__="redacted"',
    '-D__TIME__="redacted"',
    "-ffile-compilation-dir=.",
    "-no-canonical-prefixes",
]

_LIBCXXABI_COPTS = [
    "-std=c++23",
    # The prebuilt libc++abi has its assertions enabled.
    "-D_DEBUG",
    "-UNDEBUG",
    "-D_LIBCXXABI_BUILDING_LIBRARY",
    "-D_LIBCXXABI_LINK_PTHREAD_LIB",
    "-funwind-tables",
]

_LIBCXX_COPTS = [
    "-std=c++26",
    "-DNDEBUG",
    "-fvisibility-inlines-hidden",
    "-fvisibility=hidden",
    "-D_LIBCPP_REMOVE_TRANSITIVE_INCLUDES",
    # Make lld add -lpthread and -lrt to every link of the static library.
    "-D_LIBCPP_LINK_PTHREAD_LIB",
    "-D_LIBCPP_LINK_RT_LIB",
    "-DLIBCXX_BUILDING_LIBCXXABI",
    # charconv.cpp shares its floating point parser with llvm-libc.
    "-DLIBC_NAMESPACE=__llvm_libc_common_utils",
]

_LINKOPTS = [
    _TARGET_FLAG,
    "-fuse-ld=lld",
    "-shared",
    "-nostdlib++",
    "-rtlib=compiler-rt",
    "--unwindlib=none",
    "-no-canonical-prefixes",
    "-Wl,-z,nodelete",
    "-Wl,--build-id=sha1",
]

def _run(ctx, tool, args, **kwargs):
    ctx.actions.run(
        executable = tool[CcToolInfo].tool,
        arguments = tool[CcToolInfo].args + [args],
        env = tool[CcToolInfo].env,
        tools = [
            tool[DefaultInfo].files,
            tool[DefaultInfo].default_runfiles.files,
        ],
        **kwargs
    )

def _compile(ctx, srcs, copts, inputs):
    """Compiles each of `srcs` and returns the object files."""
    objects = []
    for src in srcs:
        obj = ctx.actions.declare_file("{}/{}.o".format(ctx.label.name, src.owner.name))
        args = ctx.actions.args()
        args.add_all(copts)
        args.add("-frandom-seed=" + src.owner.name)
        args.add("-c", src)
        args.add("-o", obj)
        _run(
            ctx,
            ctx.attr.clang,
            args,
            inputs = depset([src], transitive = [inputs]),
            outputs = [obj],
            mnemonic = "LibcxxCompile",
            progress_message = "Compiling {} for %{{label}}".format(src.owner.name),
        )
        objects.append(obj)
    return objects

def _link(ctx, name, objects, linkopts, inputs):
    """Creates lib<name>.a and lib<name>.so out of libunwind and `objects`."""
    static_lib = ctx.actions.declare_file("{}/lib{}.a".format(ctx.label.name, name))
    args = ctx.actions.args()

    # "L" adds the members of libunwind.a rather than the archive itself.
    args.add("qcLsD", static_lib)
    args.add(ctx.file.libunwind)
    args.add_all(objects)
    _run(
        ctx,
        ctx.attr.archiver,
        args,
        inputs = [ctx.file.libunwind] + objects,
        outputs = [static_lib],
        mnemonic = "LibcxxArchive",
        progress_message = "Archiving %{output}",
    )

    shared_lib = ctx.actions.declare_file("{}/lib{}.so".format(ctx.label.name, name))
    args = ctx.actions.args()
    args.add_all(linkopts)
    args.add(shared_lib.basename, format = "-Wl,-soname,%s")
    args.add("-Wl,--whole-archive", static_lib)
    args.add_all(["-Wl,--no-whole-archive", "-lm"])
    args.add("-o", shared_lib)
    _run(
        ctx,
        ctx.attr.clang,
        args,
        inputs = depset([static_lib], transitive = [inputs]),
        outputs = [shared_lib],
        mnemonic = "LibcxxLink",
        progress_message = "Linking %{output}",
    )
    return static_lib, shared_lib

def _libcxx_from_source_impl(ctx):
    imports = toolchain_import_configs(ctx.attr.toolchain_imports)
    sysroot_flag = "--sysroot=" + ctx.attr.sysroot[SysrootInfo].path
    source_root = ctx.attr.hdrs.label.workspace_root
    libcxx_src = source_root + "/libcxx/src"

    copts = _COPTS + [sysroot_flag]
    for path in imports.include_paths:
        copts.extend(["-isystem", path])
    copts.extend(ctx.attr.copts)
    compile_inputs = depset(transitive = [
        toolchain_import_files(ctx.attr.toolchain_imports),
        ctx.attr.sysroot[DefaultInfo].files,
        ctx.attr.hdrs[DefaultInfo].files,
    ])
    libcxxabi_objects = _compile(
        ctx,
        ctx.files.libcxxabi_srcs,
        copts + _LIBCXXABI_COPTS + ["-I", libcxx_src],
        compile_inputs,
    )
    libcxx_objects = _compile(
        ctx,
        ctx.files.libcxx_srcs,
        copts + _LIBCXX_COPTS + ["-I", libcxx_src, "-I", source_root + "/libc"],
        compile_inputs,
    )

    linkopts = _LINKOPTS + [sysroot_flag] + ctx.attr.linkopts
    link_inputs = depset(transitive = [
        toolchain_import_files(ctx.attr.toolchain_imports),
        ctx.attr.sysroot[DefaultInfo].files,
    ])

    # Like the prebuilt ones, libc++abi contains libunwind and libc++ contains
    # libc++abi.
    libcxxabi_a, libcxxabi_so = _link(ctx, "c++abi", libcxxabi_objects, linkopts, link_inputs)
    libcxx_a, libcxx_so = _link(ctx, "c++", libcxxabi_objects + libcxx_objects, linkopts, link_inputs)

    dynamic_runtimes = [libcxx_so, libcxxabi_so]
    static_runtimes = [libcxx_a, libcxxabi_a]
    return [
        CcToolchainImportInfo(
            include_paths = depset(order = "topological"),
            framework_paths = depset(order = "topological"),
            lib_search_paths = depset(order = "topological"),
            dynamic_runtimes = depset(dynamic_runtimes, order = "topological"),
            static_runtimes = depset(static_runtimes, order = "topological"),
        ),
        DefaultInfo(files = depset(dynamic_runtimes + static_runtimes)),
    ]

libcxx_from_source = rule(
    implementation = _libcxx_from_source_impl,
    doc = "Builds libc++ and libc++abi from source with the clang prebuilt, " +
          "as a drop-in replacement for the runtime libraries of the " +
          "cc_toolchain_import of the prebuilt libc++." +
          "\n" +
          "The rule runs clang itself instead of using the cc toolchain, " +
          "because its output is an input of that toolchain.",
    exec_compatible_with = [
        "@platforms//cpu:x86_64",
        "@platforms//os:linux",
    ],
    attrs = {
        "archiver": attr.label(
            doc = "The cc_tool of llvm-ar.",
            providers = [CcToolInfo],
            mandatory = True,
        ),
        "clang": attr.label(
            doc = "The cc_tool of clang.",
            providers = [CcToolInfo],
            mandatory = True,
        ),
        "copts": attr.string_list(
            doc = "Additional compiler flags, e.g. the ones of a sanitizer.",
        ),
        "hdrs": attr.label(
            doc = "The files of the LLVM source tree the sources include. " +
                  "Its repository must have the layout of the LLVM tree.",
            mandatory = True,
        ),
        "libcxx_srcs": attr.label_list(
            doc = "The translation units of libc++.",
            allow_files = [".cpp"],
            mandatory = True,
        ),
        "libcxxabi_srcs": attr.label_list(
            doc = "The translation units of libc++abi.",
            allow_files = [".cpp"],
            mandatory = True,
        ),
        "libunwind": attr.label(
            doc = "The static libunwind to include in the libraries.",
            allow_single_file = [".a"],
            mandatory = True,
        ),
        "linkopts": attr.string_list(
            doc = "Additional flags to link the shared libraries with.",
        ),
        "sysroot": attr.label(
            doc = "A target that provides SysrootInfo and related files.",
            providers = [SysrootInfo, DefaultInfo],
            mandatory = True,
        ),
        "toolchain_imports": attr.label_list(
            doc = "The cc_toolchain_import targets to compile and link " +
                  "against, among them the headers of the prebuilt libc++.",
            providers = [CcToolchainImportInfo],
            mandatory = True,
        ),
    },
    provides = [CcToolchainImportInfo, DefaultInfo],
)
