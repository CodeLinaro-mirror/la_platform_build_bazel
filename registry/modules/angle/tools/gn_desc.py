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
"""Runs `gn desc` on an ANGLE source tree that gclient never synced.

gn_to_bazel.py reads the JSON of `gn desc <out> "//*" --format=json`. In a
complete ANGLE checkout (depot_tools and `gclient sync`, several GB) gn
prints it directly. This script gets the same JSON from the extracted source
archive alone. From the revisions that ANGLE's DEPS file pins, it fetches

  - Chromium's build, buildtools and testing directories (a few MB),
  - gn itself, unless --gn names one,
  - every BUILD.gn or .gni file of another dependency that gn asks for, one
    file at a time,
  - the files in EXTRA_FILES, which gn_to_bazel.py reads,

writes build/config/gclient_args.gni the way gclient does, and runs
`gn gen` and `gn desc`. Nothing is compiled, so no compiler, sysroot or
other binary dependency is needed; the args file has to switch off what
would look for them (see args.linux_x64.gn).

Runs on Linux x64. Network use: anonymous HTTPS GET to the googlesource.com
hosts named in DEPS and to chrome-infra-packages.appspot.com (gn).
"""

import argparse
import base64
import io
import os
import plistlib
import re
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile

# DEPS entries that gn needs as whole directories.
DIRECTORIES = ("build", "buildtools", "testing")

# Single files that gn does not ask for but gn_to_bazel.py reads: the build
# downloads them, and it computes their checksums (FETCHED_FILES there).
EXTRA_FILES = (
    "third_party/zlib/google/compression_utils_portable.cc",
    "third_party/zlib/google/compression_utils_portable.h",
)

GN_PACKAGE_PATH = "buildtools/linux64"
CIPD_URL = "https://chrome-infra-packages.appspot.com/dl/%s/+/%s"


class Str(str):
    """DEPS marks plain strings with Str(); other strings are conditions."""


def get(url):
    with urllib.request.urlopen(url, timeout=300) as response:
        return response.read()


class Deps:

    def __init__(self, angle_root):
        self.root = angle_root
        scope = {"Var": lambda name: "{%s}" % name, "Str": Str}
        with open(os.path.join(angle_root, "DEPS")) as f:
            exec(f.read(), scope)  # DEPS is a Python file by design.
        self.vars = scope["vars"]
        self.deps = scope["deps"]
        self.gn_args = scope.get("gclient_gn_args", [])
        self.gn_args_file = scope.get("gclient_gn_args_file")

    def git(self, path):
        """Returns (repository URL, revision) of a git dependency."""
        entry = self.deps[path]
        if isinstance(entry, dict):
            if entry.get("dep_type", "git") != "git":
                raise ValueError("%s is a %s dependency, not git"
                                 % (path, entry["dep_type"]))
            entry = entry["url"]
        url = entry.format(**{k: v for k, v in self.vars.items()
                              if isinstance(v, str)})
        repo, revision = url.rsplit("@", 1)
        if repo.endswith(".git"):
            repo = repo[:-4]
        if not re.match(r"https://[a-z0-9-]+\.googlesource\.com/", repo):
            raise ValueError("%s is not on googlesource.com: %s"
                             % (path, repo))
        return repo, revision

    def covering(self, rel_path):
        """The DEPS entry that a file of the checkout belongs to."""
        matches = [p for p in self.deps if rel_path.startswith(p + "/")]
        return max(matches, key=len) if matches else None

    def fetch_directory(self, path):
        dest = os.path.join(self.root, path)
        if os.path.isdir(dest) and os.listdir(dest):
            return
        repo, revision = self.git(path)
        data = get("%s/+archive/%s.tar.gz" % (repo, revision))
        os.makedirs(dest, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            archive.extractall(dest, filter="data")
        print("fetched %s at %s" % (path, revision[:12]))

    def fetch_file(self, rel_path):
        dest = os.path.join(self.root, rel_path)
        if os.path.isfile(dest):
            return
        path = self.covering(rel_path)
        if path is None:
            raise ValueError("no DEPS entry covers %s" % rel_path)
        repo, revision = self.git(path)
        url = "%s/+/%s/%s?format=TEXT" % (repo, revision,
                                          rel_path[len(path) + 1:])
        data = base64.b64decode(get(url))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        print("fetched %s" % rel_path)

    def fetch_gn(self):
        dest = os.path.join(self.root, GN_PACKAGE_PATH, "gn")
        if not os.path.isfile(dest):
            package = self.deps[GN_PACKAGE_PATH]["packages"][0]
            name = re.sub(r"\$\{+arch\}+", "amd64", package["package"])
            data = get(CIPD_URL % (name, package["version"]))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zipfile.ZipFile(io.BytesIO(data)) as archive, \
                    open(dest, "wb") as f:
                f.write(archive.read("gn"))
            os.chmod(dest, 0o755)
            print("fetched %s %s" % (name, package["version"]))
        return dest

    def write_gclient_args(self):
        """Writes the file `gclient sync` writes (gclient_gn_args in DEPS)."""
        variables = self.vars

        class Names(dict):
            def __missing__(self, name):
                return evaluate(variables.get(name, False))

        def evaluate(value):
            if isinstance(value, Str) or not isinstance(value, str):
                return value
            # A condition: a Python expression over other variables.
            return bool(eval(value, {"__builtins__": {}}, Names()))

        lines = ["# Written by gn_desc.py in place of gclient."]
        for name in self.gn_args:
            value = evaluate(variables[name])
            if isinstance(value, bool):
                text = "true" if value else "false"
            elif isinstance(value, str):
                text = '"%s"' % value
            else:
                text = str(value)
            lines.append("%s = %s" % (name, text))
        path = os.path.join(self.root, self.gn_args_file)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")


# ANGLE's .gn names a Python inside the checkout, which gclient would fetch.
SCRIPT_EXECUTABLE = "--script-executable=" + sys.executable


def prepare_cross_os_stubs(angle_root, args_text):
    """Creates minimal metadata stubs when describing non-Linux targets on Linux.

    Nothing is compiled during `gn gen` / `gn desc`, so only the version plist
    files that Chromium's GN SDK probe reads are needed for macOS.
    """
    match = re.search(r'^\s*target_os\s*=\s*"([^"]+)"', args_text, re.MULTILINE)
    target_os = match.group(1) if match else "linux"
    if target_os == "mac" and sys.platform != "darwin":
        xcode_dir = os.path.join(angle_root, "build", "mac_files", "xcode_binaries")
        version_plist = os.path.join(xcode_dir, "Contents", "version.plist")
        if not os.path.isfile(version_plist):
            os.makedirs(os.path.dirname(version_plist), exist_ok=True)
            with open(version_plist, "wb") as f:
                plistlib.dump(
                    {
                        "CFBundleShortVersionString": "26.5",
                        "ProductBuildVersion": "25F70",
                    },
                    f,
                )
        sys_ver_plist = os.path.join(
            xcode_dir,
            "Contents",
            "Developer",
            "Platforms",
            "MacOSX.platform",
            "Developer",
            "SDKs",
            "MacOSX.sdk",
            "System",
            "Library",
            "CoreServices",
            "SystemVersion.plist",
        )
        if not os.path.isfile(sys_ver_plist):
            os.makedirs(os.path.dirname(sys_ver_plist), exist_ok=True)
            with open(sys_ver_plist, "wb") as f:
                plistlib.dump(
                    {
                        "ProductVersion": "26.5",
                        "ProductBuildVersion": "25F70",
                    },
                    f,
                )


def gn_gen(deps, gn, out_dir, limit):
    """Runs `gn gen`, fetching each file it cannot find, until it succeeds."""
    command = [gn, "gen", out_dir, SCRIPT_EXECUTABLE]
    for _ in range(limit):
        result = subprocess.run(command, cwd=deps.root, capture_output=True,
                                text=True)
        output = result.stdout + result.stderr
        if result.returncode == 0:
            print(output.strip().splitlines()[-1])
            return
        missing = (re.search(r'I resolved this to "([^"]+)"', output)
                   or re.search(r'Unable to load "([^"]+)"', output))
        if not missing:
            sys.exit("gn gen failed:\n" + output)
        try:
            deps.fetch_file(os.path.relpath(missing.group(1), deps.root))
        except (ValueError, urllib.error.HTTPError) as error:
            sys.exit("gn gen needs a file that cannot be fetched (%s):\n%s"
                     % (error, output))
    sys.exit("gn gen still fails after fetching %d files." % limit)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--angle-root", required=True,
                        help="the extracted ANGLE source archive")
    parser.add_argument("--args", required=True,
                        help="GN args file, e.g. args.linux_x64.gn")
    parser.add_argument("--out", required=True,
                        help="where to write the gn desc JSON")
    parser.add_argument("--gn", help="gn binary; default: the one DEPS pins")
    parser.add_argument("--gn-out", default="out/bazel",
                        help="GN build directory inside the source tree; "
                        "pass the same to gn_to_bazel.py as //<gn-out>")
    parser.add_argument("--max-files", type=int, default=100,
                        help="stop after fetching this many single files")
    args = parser.parse_args()

    deps = Deps(os.path.abspath(args.angle_root))
    for path in DIRECTORIES:
        deps.fetch_directory(path)
    for path in EXTRA_FILES:
        deps.fetch_file(path)
    gn = os.path.abspath(args.gn) if args.gn else deps.fetch_gn()
    deps.write_gclient_args()

    out_dir = os.path.join(deps.root, args.gn_out)
    os.makedirs(out_dir, exist_ok=True)
    with open(args.args) as src:
        args_text = src.read()
    prepare_cross_os_stubs(deps.root, args_text)
    with open(os.path.join(out_dir, "args.gn"), "w") as dst:
        dst.write(args_text)
    gn_gen(deps, gn, args.gn_out, args.max_files)

    desc = subprocess.run([gn, "desc", args.gn_out, "//*", "--format=json",
                           SCRIPT_EXECUTABLE],
                          cwd=deps.root, capture_output=True, text=True)
    if desc.returncode != 0:
        sys.exit("gn desc failed:\n" + desc.stdout + desc.stderr)
    if not desc.stdout.lstrip().startswith("{"):
        sys.exit("gn desc printed unexpected output before JSON:\n"
                 + desc.stdout[:500])
    with open(args.out, "w") as f:
        f.write(desc.stdout)
    print("wrote %s" % args.out)


if __name__ == "__main__":
    main()
