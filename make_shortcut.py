"""
Создаёт ярлык «Цветофильтр» на рабочем столе.
Запускать один раз: python make_shortcut.py
Ярлык открывает приложение без чёрного окна консоли.
Положи этот файл в одну папку с color_app.py и color_core.py.
"""
import subprocess
import sys
from pathlib import Path

if sys.platform != "win32":
    sys.exit("Этот скрипт работает только на Windows.")

here = Path(__file__).resolve().parent
app = here / "color_app.py"
if not app.exists():
    sys.exit(f"Не нашёл {app}. Положи make_shortcut.py рядом с color_app.py.")

python = Path(sys.executable)
pythonw = python.with_name("pythonw.exe")  # python без консольного окна
target = pythonw if pythonw.exists() else python


def q(value):
    """Экранирование для одинарных кавычек в PowerShell."""
    return str(value).replace("'", "''")


script = f"""
$desktop = [Environment]::GetFolderPath('Desktop')
$link = Join-Path $desktop 'Цветофильтр.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$s.TargetPath = '{q(target)}'
$s.Arguments = '"{q(app)}"'
$s.WorkingDirectory = '{q(here)}'
$s.Description = 'Цветофильтр'
$s.Save()
"""

result = subprocess.run(
    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
    capture_output=True, text=True, encoding="utf-8", errors="replace",
)

if result.returncode == 0:
    print("Готово: ярлык «Цветофильтр» создан на рабочем столе.")
    print("Чтобы закрепить на панели задач: правая кнопка по ярлыку -> Закрепить на панели задач.")
else:
    print("Не получилось создать ярлык:")
    print(result.stderr or result.stdout)
