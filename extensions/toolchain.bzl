"""Module extension providing repositories for custom toolchains."""

load("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive")
load("@bazel_tools//tools/build_defs/repo:local.bzl", "new_local_repository")
load("@rules_gcs//gcs:repo_rules.bzl", "gcs_archive")
load("//rules:overlay_repository.bzl", "overlay_repository")
load("//toolchains/cc:repository_rules.bzl", "llvm_runtimes_source_repository", "msvc_tools_repository", "windows_sdk_repository", "xcode_tools_repository")

_BAZEL_WINDOWS_URL = "https://releases.bazel.build/9.3.2/release/bazel-9.3.2-windows-x86_64.exe"
_BAZEL_WINDOWS_SHA256 = "f395acbf1e6ffa714ef2da9e65403b0633f7cab8db2df90fe3a1ac89bab6ba2e"

# The LLVM revision each clang prebuilt is built from ("Base revision" in its
# clang_source_info.md) and the sha256 digests of its source archives:
# - gcs_sha256: trimmed archive in gs://emu-next-bazel/llvm/llvm-runtimes-<commit>.tar.gz
#   (used for internal builds when MULTISOURCE_REPO_TYPE != "aosp").
# - github_sha256: full upstream GitHub archive (used for --config=aosp builds).
# TSAN builds compile libc++ and libc++abi from these sources.
_LLVM_SOURCES = {
    "clang-r614150": {
        "commit": "2cf353b5e8560723409f3f9164bddec76f499963",
        "gcs_sha256": "902135ac4c9c893f51f680f9140e52c00f25e6b95f8c652b15fce0d6104d0e7b",
        "github_sha256": "788f12a7f8a8b61e585db8dfc4f113c7838814d5c4f4b73b1e8ac27091800f93",
    },
}

def _windows_test_tools_repo_impl(repo_ctx):
    """Ensures tw.exe and xml.exe exist in @bazel_tools//tools/test for remote Windows test execution."""
    if not repo_ctx.os.name.lower().startswith("windows"):
        test_dir = repo_ctx.path(Label("@bazel_tools//tools/test:BUILD")).dirname
        tw_exe = test_dir.get_child("tw.exe")
        xml_exe = test_dir.get_child("xml.exe")
        if not tw_exe.exists or not xml_exe.exists:
            repo_ctx.download(
                url = _BAZEL_WINDOWS_URL,
                output = "bazel_windows.zip",
                sha256 = _BAZEL_WINDOWS_SHA256,
            )
            python = repo_ctx.which("python3")
            if python:
                repo_ctx.execute([
                    python,
                    "-c",
                    (
                        "import zipfile, shutil, os; " +
                        "d = r'{0}'; " +
                        "st = os.stat(os.path.join(d, 'BUILD')); " +
                        "z = zipfile.ZipFile('bazel_windows.zip'); " +
                        "[shutil.copyfileobj(z.open('embedded_tools/tools/test/' + f), open(os.path.join(d, f), 'wb')) for f in ('tw.exe', 'xml.exe')]; " +
                        "[os.chmod(os.path.join(d, f), 0o755) for f in ('tw.exe', 'xml.exe')]; " +
                        "[os.utime(os.path.join(d, f), (st.st_atime, st.st_mtime)) for f in ('tw.exe', 'xml.exe')]"
                    ).format(test_dir),
                ])
    repo_ctx.file("BUILD.bazel", "exports_files(['defs.bzl'])\n")
    repo_ctx.file("defs.bzl", "WINDOWS_TEST_TOOLS_READY = True\n")

windows_test_tools_repository = repository_rule(
    implementation = _windows_test_tools_repo_impl,
    local = True,
)

def _toolchain_impl(ctx):
    # type: (module_ctx) -> None
    windows_test_tools_repository(name = "windows_test_tools")
    tool_versions = {}  # type: dict[string, string]
    version_file_tag = _get_singleton_tag(ctx.modules, "version_file")
    if version_file_tag:
        tool_versions = json.decode(ctx.read(version_file_tag.label))  # type: dict[string, string]

    clang_tag = _get_singleton_tag(ctx.modules, "clang")
    if clang_tag:
        if clang_tag.version:
            tool_versions["clang"] = clang_tag.version
        if not tool_versions.get("clang"):
            fail("clang version is missing from tag", clang_tag)

        # Repositories that provide the clang compilers
        new_local_repository(
            name = "clang_linux_arm64",
            build_file = "//toolchains/cc/linux_clang:clang_arm64.BUILD",
            path = "{}/linux-arm64/{}".format(clang_tag.root_path, tool_versions["clang"]),
        )
        new_local_repository(
            name = "clang_linux_x64",
            build_file = "//toolchains/cc/linux_clang:clang.BUILD",
            path = "{}/linux-x86/{}".format(clang_tag.root_path, tool_versions["clang"]),
        )
        new_local_repository(
            name = "clang_mac_all",
            build_file = "//toolchains/cc/mac_clang:clang.BUILD",
            path = "{}/darwin-x86/{}".format(clang_tag.root_path, tool_versions["clang"]),
        )
        new_local_repository(
            name = "clang_win_x64",
            build_file = "//toolchains/cc/windows_clang:clang.BUILD",
            path = "{}/windows-x86/{}".format(clang_tag.root_path, tool_versions["clang"]),
        )

        llvm_source = _LLVM_SOURCES.get(tool_versions["clang"], {})
        use_gcs_mirror = ctx.getenv("MULTISOURCE_REPO_TYPE", "goog") != "aosp"
        llvm_runtimes_source_repository(
            name = "llvm_runtimes_src",
            build_file = "//toolchains/cc/linux_clang:llvm_runtimes_src.BUILD",
            clang_source_info = "@clang_linux_x64//:clang_source_info.md",
            clang_version = tool_versions["clang"],
            commit = llvm_source.get("commit", ""),
            paths = [
                "libc",
                "libcxx/src",
                "libcxxabi/src",
            ],
            sha256 = llvm_source.get("gcs_sha256" if use_gcs_mirror else "github_sha256", ""),
            use_gcs_mirror = use_gcs_mirror,
        )

        overlay_repository(
            name = "gcc_lib",
            path = "prebuilts/gcc/linux-x86/host/x86_64-linux-glibc2.17-4.8",
            not_found_ok = True,
            overlay_files = {"BUILD.bazel": "//toolchains/cc/linux_clang:gcc_lib.BUILD"},
        )

        # Debian Bullseye (glibc 2.31) arm64 sysroot published by Chromium; see
        # "bullseye_arm64" in https://chromium.googlesource.com/chromium/src/+/9754d6acd2be/build/linux/sysroot_scripts/sysroots.json.
        http_archive(
            name = "sysroot_linux_arm64",
            build_file = "//toolchains/cc/linux_clang:sysroot_arm64.BUILD",
            sha256 = "c7176a4c7aacbf46bda58a029f39f79a68008d3dee6518f154dcf5161a5486d8",
            type = "tar.xz",
            urls = ["https://commondatastorage.googleapis.com/chrome-linux-sysroot/c7176a4c7aacbf46bda58a029f39f79a68008d3dee6518f154dcf5161a5486d8"],
        )

        # Host or hermetic SDKs
        if ctx.os.name.lower().startswith("windows") and ctx.getenv("CC_ALLOW_HOST_SDK", "1") in ("1", "true"):
            msvc_tools_repository(
                name = "vctools",
                build_file = "//toolchains/cc/windows_clang:vctools.BUILD",
            )
            windows_sdk_repository(
                name = "windows_sdk",
                build_file = "//toolchains/cc/windows_clang:sdk.BUILD",
                sdk_path = "C:\\Program Files (x86)\\Windows Kits\\10",
            )
            overlay_repository(
                name = "dism_adk",
                path = "C:\\Program Files (x86)\\Windows Kits\\10\\Assessment and Deployment Kit\\Deployment Tools\\SDKs\\DismApi",
                not_found_ok = True,
                overlay_files = {"BUILD.bazel": "//toolchains/cc/windows_clang:dism_adk.BUILD"},
            )
        else:
            gcs_archive(
                name = "vctools",
                build_file = "//toolchains/cc/windows_clang:vctools.BUILD",
                sha256 = "b81eb4a39b7c60be1c2c30fbc1349e64e6877043a153ce9258c637879aa3d810",
                url = "gs://emu-next-bazel/hermetic-msvc/msvc_tools_14.50.35717_202612042228.tar.zst",
            )
            gcs_archive(
                name = "windows_sdk",
                build_file = "//toolchains/cc/windows_clang:sdk.BUILD",
                sha256 = "9ac04c455e51202e0709ecbce621996d0e82c00131ce6816304ad4deebc88c5c",
                url = "gs://emu-next-bazel/hermetic-msvc/windows_sdk_10.0.26100.18.tar.zst",
            )
            gcs_archive(
                name = "dism_adk",
                build_file = "//toolchains/cc/windows_clang:dism_adk.BUILD",
                sha256 = "0be7ea15da5237bf172d56339a066a663cf38becdc33ca0dce352b896c60ec56",
                url = "gs://emu-next-bazel/hermetic-msvc/windows_adk_dismapi_10.1.26100.9457.tar.zst",
            )

        if ctx.os.name.lower().startswith("mac") and ctx.getenv("CC_ALLOW_HOST_SDK", "1") in ("1", "true"):
            xcode_tools_repository(
                name = "xcode_tools",
                build_file = "//toolchains/cc/mac_clang:xcode.BUILD",
                sdk_versions = [
                    "26",
                    "",
                ],
            )
        else:
            gcs_archive(
                name = "xcode_tools",
                build_file = "//toolchains/cc/mac_clang:xcode.BUILD",
                sha256 = "f796d6fd69821e9312d28bb032b94cdc47c7d59c82b41102210d59c8899f70d3",
                url = "gs://emu-next-bazel/hermetic-xcode/xcode_clt-26.4.1.0.1775747724-macos_sdk-26.4.tar.zst",
            )

    java_tag = _get_singleton_tag(ctx.modules, "java")
    if java_tag:
        if java_tag.version:
            tool_versions["java"] = java_tag.version
        if not tool_versions.get("java"):
            fail("java version is missing from tag", java_tag)

        new_local_repository(
            name = "jdk_linux",
            build_file = "//toolchains/java:linux_jdk.BUILD",
            path = "{}/{}/linux".format(java_tag.root_path, tool_versions["java"]),
        )
        new_local_repository(
            name = "jdk_mac_arm64",
            build_file = "//toolchains/java:mac_jdk.BUILD",
            path = "{}/{}/mac-arm64/Contents/Home".format(java_tag.root_path, tool_versions["java"]),
        )
        new_local_repository(
            name = "jdk_windows",
            build_file = "//toolchains/java:windows_jdk.BUILD",
            path = "{}/{}/win".format(java_tag.root_path, tool_versions["java"]),
        )

    toolchain_hub_files = {
        "cc/linux_clang/BUILD.bazel": "//toolchains/cc/linux_clang:toolchain.BUILD" if clang_tag else None,
        "cc/mac_clang/BUILD.bazel": "//toolchains/cc/mac_clang:toolchain.BUILD" if clang_tag else None,
        "cc/windows_clang/BUILD.bazel": "//toolchains/cc/windows_clang:toolchain.BUILD" if clang_tag else None,
        "java/linux/BUILD.bazel": "//toolchains/java:linux_toolchain.BUILD" if java_tag else None,
        "java/mac_arm64/BUILD.bazel": "//toolchains/java:mac_arm64_toolchain.BUILD" if java_tag else None,
        "java/windows/BUILD.bazel": "//toolchains/java:windows_toolchain.BUILD" if java_tag else None,
        "toolchains/cc/rules.bzl": "//toolchains/cc:rules.bzl",
    }
    overlay_repository(
        name = "toolchain_hub",
        overlay_files = {k: v for k, v in toolchain_hub_files.items() if v},
        overlay_contents = {k: "" for k, v in toolchain_hub_files.items() if not v},
    )

    return ctx.extension_metadata(reproducible = True)

def _get_singleton_tag(modules, tag_class_name):
    for mod in modules:
        if not mod.is_root:
            continue
        tags = getattr(mod.tags, tag_class_name)
        if len(tags) == 1:
            return tags[0]
        elif len(tags) > 1:
            fail("multiple tags defined for", tag_class_name, ": ", tags)
    return None

_clang = tag_class(
    doc = "Hermetic CC toolchain based on android clang and gcc prebuilts.",
    attrs = {
        "root_path": attr.string(doc = "Workspace relative path up to (but excluding) host platform triples", mandatory = True),
        "version": attr.string(doc = "Directory name of the versioned clang toolchain."),
    },
)
_java = tag_class(
    doc = "The Java toolchain based on studio jdk prebuilts.",
    attrs = {
        "root_path": attr.string(doc = "Workspace relative path up to (but excluding) host platform triples", mandatory = True),
        "version": attr.string(doc = "Directory name of the versioned java toolchain."),
    },
)
_version_file = tag_class(
    doc = "A json file defining default toolchain versions.",
    attrs = {
        "label": attr.label(doc = "The label to the file.", allow_single_file = True, mandatory = True),
    },
)
toolchain = module_extension(
    doc = """Import custom toolchains from either the repo or the host.

    Has no effect if called from a submodule. Each tag class can only be called once.
    """,
    implementation = _toolchain_impl,
    tag_classes = {
        "clang": _clang,
        "java": _java,
        "version_file": _version_file,
    },
    os_dependent = True,
)
