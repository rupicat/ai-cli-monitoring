# -*- mode: python ; coding: utf-8 -*-
# Assemble the desktop monitor bundle with PyInstaller: the Windows folder or the macOS .app.
from importlib.metadata import distribution
from pathlib import Path
import subprocess
import sys
import sysconfig

root = Path(SPECPATH)
sys.path.insert(0, str(root))
from monitor_app.app_version import read_app_version
from monitor_app.hook_integrations import HOOK_EXE, HOOK_SCRIPT
from scripts.bundle_notices import QT_NOTICE_VERSION, third_party_notice_files

WINDOWS, MACOS = sys.platform == 'win32', sys.platform == 'darwin'
if not (WINDOWS or MACOS):
    raise SystemExit('This bundle is built on Windows or macOS.')
app_name = 'AI CLI 모니터' if WINDOWS else 'AI CLI Monitor'
app_version = read_app_version()
work = Path(workpath)
work.mkdir(parents=True, exist_ok=True)
bundle_version = work / 'VERSION'
bundle_version.write_text(f'{app_version}\n', encoding='ascii')

if WINDOWS:
    from PyInstaller.utils.win32 import versioninfo
    from monitor_app.codex_approval import WATCH_EXE, compile_approval_watch

    version_parts = (*map(int, app_version.split('.')), 0)
    windows_version = versioninfo.VSVersionInfo(
        ffi=versioninfo.FixedFileInfo(
            filevers=version_parts, prodvers=version_parts, mask=0x3f,
            flags=0, OS=0x40004, fileType=0x1, subtype=0, date=(0, 0),
        ),
        kids=[
            versioninfo.StringFileInfo([versioninfo.StringTable('041204b0', [
                versioninfo.StringStruct('FileDescription', app_name),
                versioninfo.StringStruct('ProductName', app_name),
                versioninfo.StringStruct('FileVersion', app_version),
                versioninfo.StringStruct('ProductVersion', app_version),
                versioninfo.StringStruct('OriginalFilename', f'{app_name}.exe'),
                versioninfo.StringStruct('InternalName', app_name),
            ])]),
            versioninfo.VarFileInfo([versioninfo.VarStruct('Translation', [1042, 1200])]),
        ],
    )
    approval_watch = work / WATCH_EXE
    compile_approval_watch(root / 'codex_approval_watch.cs', approval_watch)
    platform_files = [(str(root / 'ai-cli-monitor.ico'), '.'), (str(approval_watch), '.')]
    python_license = Path(sys.base_prefix) / 'LICENSE.txt'
    entry_script, app_icon = root / 'ai_cli_monitor.pyw', root / 'ai-cli-monitor.ico'
    app_options = {'version': windows_version}
    hook_options = {'name': Path(HOOK_EXE).stem, 'hide_console': 'hide-early'}
else:
    # The app has no larger picture of its icon than the 64 pixels in the Windows icon file.
    icon_set = work / 'icon.iconset'
    icon_set.mkdir(exist_ok=True)
    largest = work / 'icon-64.png'
    subprocess.run(['sips', '-s', 'format', 'png', str(root / 'ai-cli-monitor.ico'), '--out', str(largest)],
                   check=True, capture_output=True)
    for size in (16, 32, 128, 256):
        for scale, suffix in ((1, ''), (2, '@2x')):
            subprocess.run(['sips', '-z', str(size * scale), str(size * scale), str(largest), '--out',
                            str(icon_set / f'icon_{size}x{size}{suffix}.png')], check=True, capture_output=True)
    app_icon = work / 'icon.icns'
    subprocess.run(['iconutil', '-c', 'icns', str(icon_set), '-o', str(app_icon)], check=True)
    platform_files = []
    python_license = Path(sysconfig.get_path('stdlib')) / 'LICENSE.txt'
    entry_script = root / 'ai_cli_monitor.py'
    app_options = {}
    # The hook rules in hook_integrations look for this file name on every system, so it keeps its .exe here too.
    hook_options = {'name': HOOK_EXE}

# The Qt notice names the version this bundle holds and where that version's source is.
qt_version = distribution('PySide6_Essentials').version
if qt_version != QT_NOTICE_VERSION:
    raise ValueError(f'Qt {qt_version} needs a new third-party notice review (tracked: {QT_NOTICE_VERSION}).')
notice_platform = 'windows' if WINDOWS else 'macos'
qt_notice = work / 'QT-NOTICE.txt'
qt_notice.write_text((root / 'licenses' / 'QT-NOTICE.txt').read_text(encoding='utf-8').format(
    version=qt_version, series='.'.join(qt_version.split('.')[:2])), encoding='utf-8')
license_files = [
    (str(python_license), 'licenses/python'),
    (str(qt_notice), 'licenses/qt'),
    *((str(root / path), path.parent.as_posix()) for path in third_party_notice_files(root, notice_platform)),
    *((str(root / 'licenses' / name), 'licenses/qt') for name in ('LGPL-3.0.txt', 'GPL-3.0.txt')),
]
# Windows has no time zone data of its own, so tzdata goes into its bundle; PyObjC passes a later launch's show
# request and reports app switches on macOS, and the notice in its Cocoa package is the one for all of PyObjC.
for package in ('PyInstaller', 'tzdata' if WINDOWS else 'pyobjc-framework-Cocoa'):
    dist = distribution(package)
    notices = [
        (str(dist.locate_file(file)), str(Path('licenses') / package.lower().split('-')[0] / Path(*file.parts[2:-1])))
        for file in dist.files or () if len(file.parts) > 2 and file.parts[1] == 'licenses'
    ]
    if not notices:
        raise FileNotFoundError(f'No license files found for {package}')
    license_files.extend(notices)
for package in ('PySide6_Essentials', 'shiboken6'):  # what is inside the Qt libraries, as their packages list it
    dist = distribution(package)
    components = [
        (str(dist.locate_file(file)), 'licenses/qt/sbom') for file in dist.files or ()
        if file.parent.name == 'sboms' and file.suffix == '.spdx' and 'tools' not in file.name
    ]
    if not components:
        raise FileNotFoundError(f'No component list found for {package}')
    license_files.extend(components)

# The monitor draws with QtCore, QtGui and QtWidgets alone. PyInstaller adds these for every Qt program;
# the monitor loads no Qt translation, reads only PNG and ICO pictures and opens no network connection through Qt.
unused_qt_modules = ['PySide6.QtDBus', 'PySide6.QtNetwork']
unused_qt_folders = {'translations', 'networkinformation', 'tls'}
unused_qt_plugins = {
    'qgif', 'qicns', 'qjpeg', 'qmacheif', 'qmacjp2', 'qsvg', 'qtga', 'qtiff', 'qwbmp', 'qwebp',  # imageformats
    'qsvgicon', 'qtuiotouchplugin', 'qminimal', 'qoffscreen',  # iconengines, generic, platforms
}


def used_by_the_monitor(entry):
    """False for a Qt translation or plugin the monitor never loads. Qt looks for these only when asked."""
    parts = Path(entry[0]).parts
    if 'PySide6' not in parts:
        return True
    plugin = parts[-1].lower().split('.')[0].removeprefix('lib')
    return not (unused_qt_folders.intersection(parts) or ('plugins' in parts and plugin in unused_qt_plugins))


a = Analysis(
    [str(entry_script)],
    pathex=[str(root)],
    binaries=[],
    datas=[
        *platform_files,
        (str(bundle_version), '.'),
        *license_files,
        (str(root / 'LICENSE'), '.'),
        (str(root / 'assets'), 'assets'),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=unused_qt_modules,
    noarchive=False,
)
a.binaries = [entry for entry in a.binaries if used_by_the_monitor(entry)]
a.datas = [entry for entry in a.datas if used_by_the_monitor(entry)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name=app_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(app_icon),
    **app_options,
)
hook_analysis = Analysis([str(root / HOOK_SCRIPT)], pathex=[str(root)], hookspath=[])
hook_exe = EXE(
    PYZ(hook_analysis.pure), hook_analysis.scripts, [],
    exclude_binaries=True,
    console=True,
    upx=False,
    **hook_options,
)
coll = COLLECT(
    exe, hook_exe, a.binaries, a.datas, hook_analysis.binaries, hook_analysis.datas,
    strip=False, upx=False, name=app_name,
)
if MACOS:
    app = BUNDLE(
        coll,
        name=f'{app_name}.app',
        icon=str(app_icon),
        bundle_identifier='ai-cli-monitoring.monitor',
        version=app_version,
        # PyInstaller marks a bundle that holds a console program, here the hook, as one without windows.
        info_plist={'CFBundleVersion': app_version, 'LSBackgroundOnly': False, 'NSHighResolutionCapable': True},
    )
