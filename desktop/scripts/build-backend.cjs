'use strict'
/**
 * Cross-platform helper to invoke PyInstaller on the backend.
 *
 * Resolution order for the pyinstaller binary:
 *   1) backend/.venv/{Scripts,bin}/pyinstaller   (local dev)
 *   2) `pyinstaller` from PATH                   (CI / global install)
 *
 * Environment variables forwarded to PyInstaller / the bundled backend:
 *   XAUTOPOST_RESET_KEY  — Developer recovery key for profile password reset.
 *                          Set this before building to bake it into the binary.
 *                          Example:  XAUTOPOST_RESET_KEY=MyKey npm run build:mac
 */

const { execSync } = require('child_process')
const { existsSync } = require('fs')
const { join, resolve } = require('path')

const root = resolve(__dirname, '..', '..')
const backendDir = join(root, 'backend')
const isWin = process.platform === 'win32'
const venvBin = join(backendDir, '.venv', isWin ? 'Scripts' : 'bin')
const venvPyinstaller = join(venvBin, isWin ? 'pyinstaller.exe' : 'pyinstaller')

const cmd = existsSync(venvPyinstaller) ? venvPyinstaller : 'pyinstaller'
console.log(`[build-backend] using: ${cmd}`)

// Forward XAUTOPOST_RESET_KEY to the PyInstaller subprocess so pydantic-settings
// can read it and embed the value into the frozen binary at build time.
if (process.env.XAUTOPOST_RESET_KEY) {
  console.log('[build-backend] XAUTOPOST_RESET_KEY is set — password reset feature will be enabled in this build')
} else {
  console.warn('[build-backend] WARNING: XAUTOPOST_RESET_KEY not set — password reset feature will be disabled')
}

try {
  execSync(`"${cmd}" build.spec --clean --noconfirm`, {
    cwd: backendDir,
    stdio: 'inherit',
    env: { ...process.env },
  })
} catch (e) {
  console.error('[build-backend] pyinstaller failed')
  console.error(
    '[build-backend] hint: cd backend && pip install -e ".[dev]"  (or activate venv first)',
  )
  process.exit(1)
}

console.log(
  `[build-backend] done -> ${join(backendDir, 'dist', 'xautopost-backend')}`,
)
