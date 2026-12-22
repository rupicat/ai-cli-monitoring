# Qt 6.12.1 third-party notices

The notice files are grouped by what the Windows x64 and Intel macOS 0.13.0 packages carry.
The files under `common/` accompany both packages. The files under `windows/` or
`macos/` accompany the corresponding package and are indexed by that directory's `NOTICES.txt`.
The OpenSSL runtime notices are under [licenses/openssl](../../openssl/).

## Build evidence

The SPDX documents from the Qt Online Installer were matched to the `ExternalDocumentRef`
namespace and SHA-1 recorded in each release's `pyside6-essentials-6.12.1.spdx`.
The module and platform-plugin dependencies were compared with the files carried by the
PyInstaller bundle. The released Windows Qt Core, GUI, Widgets, and Network DLLs match
the corresponding SDK files in their PE code and read-only data sections. The released Intel
Qt Core, GUI, Widgets, Network, and D-Bus frameworks match the Intel Mach-O UUIDs in the
macOS SDK. License files and copyright notices were taken from
[QtBase v6.12.1](https://github.com/qt/qtbase/tree/v6.12.1), commit
`5af1a37e31a869cd6eb8a73d82e2c71a450e6634`. Each platform index links the
source attribution record for the corresponding component.

| Build | QtBase SPDX SHA-1 | QtSvg SPDX SHA-1 |
| --- | --- | --- |
| [Windows MSVC x64](https://download.qt.io/online/qtsdkrepository/windows_x86/desktop/qt6_6121/qt6_6121_msvc2022_64/qt.qt6.6121.win64_msvc2022_64/) | `8c005e709e0bdb92e1bb0f0d78c1859853b1a342` | `3592234ab66664c49b22a4747e745bea7dbb2a1f` |
| [macOS Clang universal](https://download.qt.io/online/qtsdkrepository/mac_x64/desktop/qt6_6121/qt6_6121/qt.qt6.6121.clang_64/) | `65290f9dfa9c6970efb2a47e7ee84d54615d499b` | `5656724a4de17501735c7385759721435edc57f6` |

- Both bundles include Qt Core, GUI, Widgets, Network, SVG, and the ICO and native platform
  plugins. The macOS application includes the Intel slice of the Qt frameworks and also
  ships Qt D-Bus. A Qt Network import in the Python code is unnecessary for the Qt Network
  binary and its Public Suffix List to be present in the bundle.
- The Windows Qt build embeds zlib. On macOS, Qt Core, Network, and SVG use the operating
  system's zlib. The separately attributed zlib code in bundled FreeType is covered under
  `common/` for both builds.
- The Windows package carries `opengl32sw.dll`. Its embedded version strings identify Mesa
  11.2.2 and LLVM 3.6.2, and the DLL's PE code section matches the signed Qt archive.
  Their license texts and the Qt binary attribution reference are in
  `windows/mesa-llvmpipe/`.
- JPEG support in the Qt SDK is delivered by the JPEG image plugin. The app bundle omits
  that plugin. Other Qt SDK modules such as Qt Quick are outside the shipped binary set.

When PySide6 is updated, use the new wheel's referenced SPDX documents and its distribution
build summary to check which notices still apply. Compare the actual bundle with those
documents and update the component indexes and original texts together.
