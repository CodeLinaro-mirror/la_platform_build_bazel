# vulkan_memory_allocator (`3.1.0-dev.7e55b011`)

The Vulkan Memory Allocator header in the revision that ANGLE builds against:
`third_party/vulkan_memory_allocator` in ANGLE's `DEPS` file, commit
`7e55b011e16182fc349149abbd3aaf3b1db46421` at ANGLE `chromium/8127`.

That commit exists only on Chromium's mirror
(`https://chromium.googlesource.com/external/github.com/GPUOpen-LibrariesAndSDKs/VulkanMemoryAllocator`),
and Gitiles archives are not byte-stable, so `source.json` cannot point at it.
Instead:

- `source.json` takes the upstream commit the mirror branched from,
  `6eb62e1515072827db992c2befd80b71b2d04329` ("Version 3.1.0-development",
  2023-07-21), from GitHub.
- `patches/chromium_mirror_7e55b011.patch` is the difference in
  `include/vk_mem_alloc.h` between that commit and the mirror commit: three
  fixes cherry-picked from upstream and Chromium's own changes for clang.
  With it applied the header is identical to the mirror's (sha256
  `fed1e5069f5a014ea4c71391a43620d87f8b200d66ac7f0877abb404f1f59d12`).

The module is the header alone. A user compiles the implementation itself, in
one source file that defines `VMA_IMPLEMENTATION`, with its own choice of
Vulkan headers and `VMA_*` settings; `@angle` does so in
`third_party/vulkan_memory_allocator/vma.cpp`.

When ANGLE's `DEPS` moves to another commit of the mirror, add a version here:
find the upstream commit below the mirror's own commits
(`git log` of the mirror), point `source.json` at its GitHub archive and
regenerate the patch with `diff -u` between the two headers.
