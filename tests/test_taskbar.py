import ctypes
import sys
import tkinter as tk

import pytest

from transcrever_video import gui, taskbar


@pytest.mark.skipif(sys.platform != "win32", reason="só existe no Windows")
def test_o_processo_fica_com_o_identificador_do_app():
    taskbar.set_app_identity()
    valor = ctypes.c_wchar_p()
    ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(valor))
    assert valor.value == taskbar.APP_ID


def test_o_icone_vai_junto_com_o_app():
    assert taskbar.ICON_PATH.read_bytes()[:4] == b"\x00\x00\x01\x00"  # cabeçalho de .ico


def test_sem_o_icone_o_app_abre_assim_mesmo():
    class RaizSemIcone:
        def iconbitmap(self, **_kwargs):
            raise tk.TclError("bitmap not defined")

    taskbar.set_window_icon(RaizSemIcone())


def test_main_declara_o_identificador_antes_de_criar_a_janela(monkeypatch):
    ordem = []

    class Raiz:
        def __getattr__(self, _nome):
            return lambda *a, **k: None

    def nova_raiz():
        ordem.append("janela")
        return Raiz()

    monkeypatch.setattr(gui, "_enable_sharp_text", lambda: None)
    monkeypatch.setattr(gui, "set_app_identity", lambda: ordem.append("identificador"))
    monkeypatch.setattr(gui, "set_window_icon", lambda _root: ordem.append("icone"))
    monkeypatch.setattr(gui.tk, "Tk", nova_raiz)
    monkeypatch.setattr(gui, "App", lambda _root: Raiz())
    gui.main()
    assert ordem == ["identificador", "janela", "icone"]
