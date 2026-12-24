r"""Puts Narsil on the Windows desktop. Run it with Windows' own Python:

    py tools\install_windows.py

Creates the Desktop shortcut, or gives an existing one the current icon. The
app itself stays in this folder, so updating the code updates the app.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("LOCALAPPDATA", "")) / "Narsil"

LAUNCHER = '''import sys, traceback
sys.path.insert(0, r"{repo}")
try:
    from src.main import main
    main()
except Exception:
    import ctypes
    from pathlib import Path
    log = Path.home() / ".cache" / "narsil.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    err = traceback.format_exc()
    log.write_text(err, encoding="utf-8")
    ctypes.windll.user32.MessageBoxW(0, err[-1500:], "Narsil crashed", 0x10)
'''

SHORTCUT = r'''
$path = Join-Path ([Environment]::GetFolderPath("Desktop")) "Narsil.lnk"
$new = -not (Test-Path $path)
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
if ($new) {
    $s.TargetPath = $env:NARSIL_PYTHONW
    $s.Arguments = '"' + $env:NARSIL_LAUNCHER + '"'
    $s.WorkingDirectory = Split-Path $env:NARSIL_LAUNCHER
}
$s.IconLocation = $env:NARSIL_ICON + ",0"
$s.Description = "Your movies, with subtitles for all of them"
$s.Save()
Write-Output $(if ($new) { "Created $path" } else { "Updated $path" })
Add-Type -Namespace N -Name S -MemberDefinition '[DllImport("shell32.dll")] public static extern void SHChangeNotify(int e, uint f, IntPtr a, IntPtr b);'
[N.S]::SHChangeNotify(0x8000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
'''


def main():
    if sys.platform != "win32":
        sys.exit("Run this with Windows' Python, not from inside WSL.")
    HOME.mkdir(parents=True, exist_ok=True)
    launcher = HOME / "narsil.pyw"
    if not launcher.exists():
        launcher.write_text(LAUNCHER.format(repo=REPO), encoding="utf-8")
    elif str(REPO).split("\\")[-1] not in launcher.read_text(encoding="utf-8-sig"):
        print(f"Note: {launcher} starts a different copy of Narsil; delete it and run this again to switch.")
    # A new file name, because Windows keeps showing the cached picture for an old one.
    icon = HOME / "narsil-sword.ico"
    shutil.copyfile(REPO / "assets" / "narsil.ico", icon)
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    env = dict(os.environ, NARSIL_PYTHONW=str(pythonw), NARSIL_LAUNCHER=str(launcher), NARSIL_ICON=str(icon))
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", SHORTCUT], env=env, check=True)


if __name__ == "__main__":
    main()
