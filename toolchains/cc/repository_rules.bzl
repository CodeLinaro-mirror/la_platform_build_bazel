"""Toolchain repository rules."""

load(
    "//rules:repository_utils.bzl",
    "create_build_file",
    "create_repo_file",
    "create_workspace_file",
    "default_workspace_file_content",
    "merge_and_link_tree",
    "relative_path",
    "resolve_workspace_path",
    "run_command",
)

_LIMITED_PATHS = [
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/usr/local/sbin",
    "/usr/sbin",
    "/sbin",
]

def _xcode_tools_repository_impl(repo_ctx):
    """Creates a local repository for Xcode tools and macOS SDK from the currently selected Xcode toolchain."""

    # Watch the DEVELOPER_DIR environment variable
    if not repo_ctx.getenv("DEVELOPER_DIR"):
        # Also watch where xcode-select stores the path, if DEVELOPER_DIR is unset.
        repo_ctx.watch("/usr/share/xcode-select/xcode_dir_path")
        repo_ctx.watch("/private/var/db/xcode_select_link")

    sdk_path = _find_macos_sdk(repo_ctx)

    # While Xcode Command Line Tools has a single developer root for everything, the full
    # Xcode splits the developer root in multiple places: a top-level one, one in the
    # toolchain directory (Toolchains/XcodeDefault.xctoolchain) and one in platform
    # directory (Platforms/MacOSX.platform/Developer).
    #
    # Here we look for the top-level root and the toolchain root using 2 binaries and
    # combine them to create a single root. We don't use tools from the platform directory.
    # For Command Line Tools, there is only one root so we can just link the contents.
    roots = _find_developer_roots(repo_ctx, ["clang", "git"], sdk_path)
    if len(roots) == 1:
        repo_ctx.symlink(roots[0] + "/usr", "usr")
    else:
        merge_and_link_tree(
            repo_ctx,
            [r + "/usr" for r in roots],
            "usr",
            prune_filter = lambda _, p: ("share",) if p[0] == "share" else False,
            conf_resolver = lambda r1, r2, _: r1 if "/Toolchains/" in r1 else r2 if "/Toolchains/" in r2 else None,
        )
    repo_ctx.symlink(resolve_workspace_path(sdk_path, repo_ctx), "SDKs/MacOSX.sdk")
    create_build_file(repo_ctx.attr.build_file, repo_ctx)
    create_workspace_file(None, repo_ctx, default_workspace_file_content(
        repo_ctx.name,
        "xcode_tools_repository",
    ))

def _find_developer_roots(repo_ctx, binary_names, sdk_path):
    roots = []
    for bin in binary_names:
        result = run_command([
            "xcrun",
            "--sdk",
            sdk_path,
            "--find",
            bin,
        ], repo_ctx, environment = {"PATH": ":".join(_LIMITED_PATHS)})
        bin_dir = result.stdout.strip()
        if bin_dir in _LIMITED_PATHS:
            continue
        root = bin_dir.removesuffix("/usr/bin/{}".format(bin))
        if not root.startswith(sdk_path) and root not in roots:
            roots.append(root)
    return roots

def _find_macos_sdk(repo_ctx):
    """Links the selected macOS SDK into the repo."""
    versions = repo_ctx.attr.sdk_versions if repo_ctx.attr.sdk_versions else [""]
    result = None
    for version in versions:
        result = run_command([
            "xcrun",
            "--sdk",
            "macosx{}".format(version),
            "--show-sdk-path",
        ], repo_ctx, check = False)
        if result.return_code == 0:
            break
    if result.return_code != 0:
        if versions[-1]:
            fail(
                "None of the following macOS SDK versions are found:",
                versions,
                "Please check your selected xcode path (xcode-select -p or",
                "$DEVELOPER_DIR).",
            )
        fail(
            "Cannot find any macOS SDK. Please check your selected xcode path",
            "(xcode-select -p or $DEVELOPER_DIR). If none is installed, install",
            "Xcode Command Line Tools with 'xcode-select --install'.",
        )
    sdk_path = result.stdout.strip()
    return sdk_path

xcode_tools_repository = repository_rule(
    implementation = _xcode_tools_repository_impl,
    local = True,
    doc = "Creates a local repository for tools and macOS SDK from the currently " +
          "selected Xcode toolchain.",
    attrs = {
        "build_file": attr.label(
            doc = "A file to use as a BUILD file for this directory.",
            allow_single_file = True,
            mandatory = True,
        ),
        "sdk_versions": attr.string_list(
            doc = "The SDK versions to look for in the toolchain (e.g. 12.4, " +
                  "13.3). The first version found will be used. An empty " +
                  "string can be added at the end for the default SDK.",
            default = [""],
        ),
    },
)

def _all_vctools(vs_paths, repo_ctx):
    vctools = []
    for vs_path in vs_paths:
        vs_path = repo_ctx.path(vs_path)
        vctools_parent = vs_path.get_child("VC", "Tools", "MSVC")
        for vctools_path in vctools_parent.readdir():
            if vctools_path.get_child("include", "bit").exists:
                vctools.append(struct(vs_path = vs_path, vctools_path = vctools_path))
    return vctools

def _version_tuple(numeric_version):
    return [int(seg) for seg in numeric_version.split(".")]

def _max(items, key = None):
    if not key:
        return max(items)
    keys = [key(v) for v in items]
    return items[keys.index(max(keys))]

def _select_version(available_versions, want_versions):
    for want_version in want_versions:
        if want_version:
            if want_version in available_versions:
                return want_version
        elif available_versions:
            return _max(available_versions.keys(), key = _version_tuple)
    return None

def _msvc_tools_repository_impl(repo_ctx):
    """Creates a local repository for host installed MSVC tools."""
    environ = {k.upper(): v for k, v in repo_ctx.os.environ.items()}
    vswhere_path = environ["PROGRAMFILES(X86)"] + "\\Microsoft Visual Studio\\Installer\\vswhere.exe"
    vswhere_result = run_command([
        vswhere_path,
        "-products",
        "*",
        "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-property",
        "installationPath",
        "-format",
        "value",
    ], repo_ctx)
    vs_paths = vswhere_result.stdout.strip().splitlines()
    vctools = _all_vctools(vs_paths, repo_ctx)
    if not vctools:
        fail(
            "Cannot find any Visual Studio installation with component",
            "'Microsoft.VisualStudio.Component.VC.Tools.x86.x64'. Please install",
            "'C++ x64/x86 build tools (Latest)' from Visual Studio installer",
            "(https://visualstudio.microsoft.com/visual-cpp-build-tools/)",
        )
    vctools_by_version = {p.vctools_path.basename: p for p in vctools}
    want_versions = repo_ctx.attr.msvc_versions or [""]
    selected_version = _select_version(vctools_by_version, want_versions)
    if not selected_version:
        fail(
            "None of the following VC Tools versions are found:",
            want_versions,
            "; available versions are:",
            vctools_by_version.keys(),
        )
    selected_vctools = vctools_by_version[selected_version]
    repo_ctx.symlink(selected_vctools.vctools_path, "msvc")
    redist_parent = selected_vctools.vs_path.get_child("VC", "Redist", "MSVC")
    if redist_parent.exists:
        redist_by_version = {
            p.basename: p
            for p in redist_parent.readdir()
            if p.get_child("x64").exists or p.get_child("arm64").exists
        }
        selected_redist = _select_version(redist_by_version, [selected_version, ""])
        if selected_redist:
            repo_ctx.symlink(redist_by_version[selected_redist], "msvc_redist")
    dia_sdk_path = selected_vctools.vs_path.get_child("DIA SDK")
    repo_ctx.symlink(dia_sdk_path, "ms_dia_sdk")
    create_build_file(repo_ctx.attr.build_file, repo_ctx)
    create_workspace_file(None, repo_ctx, default_workspace_file_content(
        repo_ctx.name,
        "msvc_tools_repository",
    ))

msvc_tools_repository = repository_rule(
    implementation = _msvc_tools_repository_impl,
    local = True,
    doc = "Creates a local repository for host installed MSVC tools.",
    attrs = {
        "build_file": attr.label(
            doc = "A file to use as a BUILD file for this directory.",
            allow_single_file = True,
            mandatory = True,
        ),
        "msvc_versions": attr.string_list(
            doc = "The msvc versions to look for (e.g. 14.29.30133). " +
                  "The first version found will be used. An empty " +
                  "string can be added at the end for the latest version.",
            default = [""],
        ),
    },
)

def _get_all_win_sdk_versions(sdk_path):
    sdk_versions = []
    for versioned_sdk_include in sdk_path.get_child("Include").readdir():
        if versioned_sdk_include.get_child("um", "winsdkver.h").exists:
            sdk_versions.append(versioned_sdk_include.basename)
    return sdk_versions

def _windows_sdk_repository_impl(repo_ctx):
    """Creates a local repository for a Windows SDK."""
    sdk_path = repo_ctx.path(repo_ctx.attr.sdk_path)
    all_versions = {v: None for v in _get_all_win_sdk_versions(sdk_path)}
    if not all_versions:
        fail("Cannot find any Windows SDK installation in path", sdk_path)
    want_versions = repo_ctx.attr.sdk_versions if repo_ctx.attr.sdk_versions else [""]
    selected_version = _select_version(all_versions, want_versions)
    if not selected_version:
        fail(
            "None of the following Windows SDK versions are found in",
            str(sdk_path),
            ":",
            want_versions,
            "; available versions are:",
            all_versions.keys(),
        )
    for entry in sdk_path.readdir():
        versioned = entry.get_child(selected_version)
        if versioned.exists:
            repo_ctx.symlink(versioned, relative_path(str(entry), str(sdk_path)))
        else:
            repo_ctx.symlink(entry, relative_path(str(entry), str(sdk_path)))
    create_build_file(repo_ctx.attr.build_file, repo_ctx)
    create_workspace_file(None, repo_ctx, default_workspace_file_content(
        repo_ctx.name,
        "windows_sdk_repository",
    ))

windows_sdk_repository = repository_rule(
    implementation = _windows_sdk_repository_impl,
    local = True,
    doc = "Creates a local repository for host installed Windows SDK.",
    attrs = {
        "build_file": attr.label(
            doc = "A file to use as a BUILD file for this directory.",
            allow_single_file = True,
            mandatory = True,
        ),
        "sdk_path": attr.string(
            doc = "The installation path of Windows SDKs.",
            mandatory = True,
        ),
        "sdk_versions": attr.string_list(
            doc = "The SDK versions to look for (e.g. 10.0.19041.0). " +
                  "The first version found will be used. An empty " +
                  "string can be added at the end for the latest version.",
            default = [""],
        ),
    },
)

_GCS_LLVM_RUNTIMES_URL = "https://storage.googleapis.com/emu-next-bazel/llvm/llvm-runtimes-{}.tar.gz"
_GITHUB_LLVM_ARCHIVE_URL = "https://github.com/llvm/llvm-project/archive/{}.tar.gz"

def _llvm_runtimes_source_repository_impl(repo_ctx):
    """Extracts parts of the LLVM source tree a clang prebuilt is built from."""
    clang = repo_ctx.attr.clang_version
    commit = repo_ctx.attr.commit
    sha256 = repo_ctx.attr.sha256
    if not commit or not sha256:
        sha256_key = "gcs_sha256" if repo_ctx.attr.use_gcs_mirror else "github_sha256"
        fail("No LLVM sources (commit and {}) are pinned for {}, which sanitizer builds need to build libc++. Add them to _LLVM_SOURCES in extensions/toolchain.bzl.".format(sha256_key, clang))
    if "Base revision: [{}]".format(commit) not in repo_ctx.read(repo_ctx.attr.clang_source_info):
        fail("LLVM {} is not the base revision in the clang_source_info.md of {}. Fix _LLVM_SOURCES in extensions/toolchain.bzl.".format(commit, clang))

    if repo_ctx.attr.use_gcs_mirror:
        # Internal builds download the pre-trimmed archive directly from GCS.
        repo_ctx.download_and_extract(
            url = _GCS_LLVM_RUNTIMES_URL.format(commit),
            sha256 = sha256,
        )
        for path in repo_ctx.attr.paths:
            if not repo_ctx.path(path).exists:
                fail("Expected directory '{}' missing from trimmed LLVM runtimes archive for {} (commit {}).".format(path, clang, commit))
    else:
        # AOSP builds download the full GitHub archive and keep only what is built.
        archive = "llvm-project.tar.gz"
        repo_ctx.download(
            url = _GITHUB_LLVM_ARCHIVE_URL.format(commit),
            output = archive,
            sha256 = sha256,
        )
        for path in repo_ctx.attr.paths:
            repo_ctx.extract(
                archive,
                output = path,
                strip_prefix = "llvm-project-{}/{}".format(commit, path),
            )
        repo_ctx.delete(archive)
    create_build_file(repo_ctx.attr.build_file, repo_ctx)
    create_repo_file(repo_ctx)
    return repo_ctx.repo_metadata(reproducible = True)

llvm_runtimes_source_repository = repository_rule(
    implementation = _llvm_runtimes_source_repository_impl,
    doc = "Downloads the LLVM sources a clang prebuilt is built from and " +
          "extracts the given directories, e.g. the ones of libc++.",
    attrs = {
        "build_file": attr.label(
            doc = "A file to use as a BUILD file for this directory.",
            allow_single_file = True,
            mandatory = True,
        ),
        "clang_source_info": attr.label(
            doc = "The clang_source_info.md of the clang prebuilt.",
            allow_single_file = True,
            mandatory = True,
        ),
        "clang_version": attr.string(
            doc = "Directory name of the versioned clang toolchain.",
            mandatory = True,
        ),
        "commit": attr.string(
            doc = "The LLVM revision the clang prebuilt is based on.",
        ),
        "paths": attr.string_list(
            doc = "The directories of the LLVM source tree to extract or verify.",
            mandatory = True,
        ),
        "sha256": attr.string(
            doc = "The sha256 of the selected LLVM source archive.",
        ),
        "use_gcs_mirror": attr.bool(
            doc = "If True, download the pre-trimmed archive from the internal " +
                  "GCS mirror instead of extracting from the public GitHub archive.",
            default = True,
        ),
    },
)
