# PyInstaller spec for pdfepub-sidecar.exe
#
# Usage (from packages/backend/):
#   $VENV_PY -m PyInstaller scripts/pdfepub-sidecar.spec --clean --noconfirm
#
# Produces dist/pdfepub-sidecar/ (onedir). Tauri wraps this as an externalBin.
# BabelDOC's 119 MB asset pack (fonts, ONNX) is NOT embedded — assets are
# fetched lazily on first launch via BabelDOC's own `warmup` entry point,
# keeping the installer manageable.
# ruff: noqa
from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

block_cipher = None

# --- hidden-imports: packages with dynamic imports PyInstaller can't follow ---
hiddenimports = []
hiddenimports += collect_submodules('babeldoc')
hiddenimports += collect_submodules('pdfepub_backend')
hiddenimports += collect_submodules('anthropic')
hiddenimports += collect_submodules('openai')
hiddenimports += collect_submodules('tiktoken')
hiddenimports += collect_submodules('tiktoken_ext')
hiddenimports += collect_submodules('rapidocr_onnxruntime')
hiddenimports += collect_submodules('peewee')
hiddenimports += collect_submodules('bitstring')
# bitstring chooses its backend via importlib at runtime.
hiddenimports += ['bitstring.bitstore_bitarray', 'bitstring.bitstore_pure']

# --- data files / binaries (native .pyd/.dll brought in by C-extension deps) ---
datas = []
binaries = []
for pkg in (
    'babeldoc',
    'tiktoken',
    'tiktoken_ext',
    'onnxruntime',
    'pymupdf',
    'rapidocr_onnxruntime',
    'hyperscan',
    'opencv_python_headless',
    'shapely',
    'skimage',
    'cv2',
):
    try:
        pkg_datas, pkg_binaries, pkg_hiddens = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_binaries
        hiddenimports += pkg_hiddens
    except Exception as e:
        print(f'[spec] collect_all({pkg!r}) skipped: {e}')

# Explicit tiktoken encoder data (used by BabelDOC's token counting).
datas += collect_data_files('tiktoken_ext', includes=['**/*.tiktoken'])

a = Analysis(
    ['sidecar_entry.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Heavyweight modules we don't use — dropping them shrinks the bundle.
    excludes=[
        'tkinter', 'matplotlib', 'PIL.ImageTk', 'IPython', 'pytest',
        'pandas.io.clipboard',
    ],
    noarchive=False,
    cipher=block_cipher,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='pdfepub-sidecar',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # must be console so Tauri captures stdout/stderr for RPC
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='pdfepub-sidecar',
)
