"""Identidade do app na barra de tarefas do Windows.

Sem isso a janela é tratada como "mais um Python": aparece com o ícone do Python, separada do
atalho fixado. O atalho precisa carregar o mesmo APP_ID (propriedade System.AppUserModel.ID).
"""

import ctypes
import sys
import tkinter as tk
from pathlib import Path

APP_ID = "TranscreverVideo.App"  # mudar aqui desliga os atalhos já fixados
ICON_PATH = Path(__file__).with_name("app.ico")


def set_app_identity() -> None:
    """Declara o APP_ID do processo. Precisa rodar antes de a primeira janela existir."""
    if sys.platform != "win32":
        return
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)


def set_window_icon(root: tk.Tk) -> None:
    """Usa o ícone do app na janela e nos avisos. Sem o ícone, o app abre do mesmo jeito."""
    try:
        root.iconbitmap(default=str(ICON_PATH))
    except tk.TclError:
        pass
