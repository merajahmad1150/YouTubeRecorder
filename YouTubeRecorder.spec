# PyInstaller spec for YouTube Stream & Video Recorder
# Build with:  pyinstaller YouTubeRecorder.spec
#
# Produces dist\YouTubeRecorder\YouTubeRecorder.exe (portable, one-folder
# build - one-folder is preferred over one-file for this app since it
# starts faster and makes it obvious where logs/config/recordings live).

# -*- mode: python ; coding: utf-8 -*-

block_cipher = None

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('assets', 'assets'), ('templates', 'templates')],
    hiddenimports=[
        'ui.main_window', 'ui.archived_tab', 'ui.live_tab',
        'ui.settings_tab', 'ui.log_console',
        'core.dependencies', 'core.ytdlp_manager', 'core.streamlink_manager',
        'core.ffmpeg_manager', 'core.recorder', 'core.downloader', 'core.validator',
        'utils.timestamps', 'utils.filenames', 'utils.logging_setup',
        'utils.config', 'utils.disk',
        'ui.record_tab', 'ui.theme', 'ui.widgets', 'ui.startup_dialog',
        'core.process_utils', 'core.cdp_client', 'core.browser_session', 'core.capture_store',
        'core.container_probe', 'core.mse_assembler', 'core.clip_builder', 'core.record_engine',
        'core.record_models', 'core.record_service', 'core.record_validator', 'core.compat_builder',
        'core.hw_encoder', 'core.selftest', 'web.server', 'waitress', 'flask', 'websocket',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='YouTubeRecorder',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,   # windowed app - crashes are still caught and shown via messagebox
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='YouTubeRecorder',
)
