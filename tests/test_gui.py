import os
import threading
import time
import tkinter as tk
from pathlib import Path

import pytest

from transcrever_video import gui
from transcrever_video.cues import Cue, render_srt
from transcrever_video.download import (
    DownloadCancelled,
    DownloadedAudio,
    DownloadError,
    DownloadProgress,
)
from transcrever_video.engine import LoadedModel, TranscriptionResult
from transcrever_video.gui import App
from transcrever_video.meeting import (
    PHASE_DIARIZING,
    PHASE_TRANSCRIBING,
    MeetingResult,
    save_meeting,
)
from transcrever_video.models import SEGMENTATION
from transcrever_video.progress import Progress
from transcrever_video.speakers import Turn


@pytest.fixture(scope="session")
def tk_root():
    """Uma única janela Tk para a execução inteira dos testes.

    Criar um Tk() por teste falhava ao acaso no CI do Windows ("Can't find a usable init.tcl",
    ~6% por criação, em Python 3.12 e 3.13). Com uma só criação, e algumas tentativas, o
    problema some.
    """
    root = None
    error: tk.TclError | None = None
    for _attempt in range(3):
        try:
            root = tk.Tk()
            break
        except tk.TclError as caught:
            error = caught
            time.sleep(1)
    if root is None:
        if os.environ.get("REQUIRE_GUI"):
            raise error  # no CI, não abrir a janela é falha, e não um teste "pulado"
        pytest.skip(f"sem ambiente gráfico: {error}")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture(autouse=True)
def avisos(monkeypatch):
    """Grava os avisos em janela (showinfo) em vez de abri-los: um aviso de verdade travaria o
    teste esperando um clique. Cada item é (título, mensagem)."""
    mostrados: list[tuple[str, str]] = []
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *a: mostrados.append(a))
    return mostrados


@pytest.fixture
def app(tk_root):
    window = App(tk_root)
    yield window
    # Solta a variável do Tk ainda na thread principal: se ela fosse descartada por outra
    # thread (coleta de lixo), o Tk reclama "main thread is not in main loop".
    window.view_var = None
    window.meeting_var = None
    window.destroy()  # cancela agendamentos e atalhos, para um teste não vazar para o seguinte


def wait_for_worker(app: App) -> None:
    """Espera a thread de trabalho acabar. Folga grande: sob CPU saturada 5 s já não bastou."""
    app.worker.join(timeout=60)
    assert not app.worker.is_alive(), "a thread de trabalho não terminou a tempo"


def state(widget) -> str:
    return str(widget["state"])


def content(app: App) -> str:
    return app.text.get("1.0", "end-1c")


def drain(app: App) -> None:
    """Processa as mensagens da thread, como o _poll faz na janela de verdade."""
    while not app.messages.empty():
        kind, payload = app.messages.get()
        app._handle(kind, payload)


def run_file(app: App, tmp_path: Path, name: str, lines: list[str]) -> Path:
    """Simula, sem thread, o que a thread de trabalho manda para a janela."""
    media = tmp_path / name
    media.write_bytes(b"x")
    app.add_files([media])
    txt, srt = tmp_path / f"{media.stem}.txt", tmp_path / f"{media.stem}.srt"
    cues = tuple(Cue(i * 5.0, i * 5.0 + 5.0, line) for i, line in enumerate(lines))
    txt.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    srt.write_text(render_srt(cues), encoding="utf-8")
    app._handle("file_start", (1, 1, media))
    for number, line in enumerate(lines):
        app._handle("text", (media, line if number == 0 else "\n" + line))
    result = TranscriptionResult(txt, srt, len(lines), False, 1.0, cues)
    app._handle("file_done", (media, result))
    return media


def srt_texts(tmp_path: Path, stem: str) -> list[str]:
    """Só as linhas de texto do .srt (sem número nem horário)."""
    blocks = (tmp_path / f"{stem}.srt").read_text(encoding="utf-8").strip().split("\n\n")
    return [block.split("\n", 2)[2] for block in blocks if block]


def select(app: App, index: int) -> None:
    app.listbox.selection_clear(0, "end")
    app.listbox.selection_set(index)
    app._on_select()


def edit(app: App, extra: str) -> None:
    app.text.insert("end", extra)
    app.update()  # processa o aviso <<Modified>>, que o Tk entrega na fila de eventos


def test_destruir_o_app_nao_deixa_agendamentos_nem_atalhos_na_raiz(tk_root):
    # Regressão: cancelar um agendamento da raiz pelo objeto errado fazia o Tkinter estourar
    # "can't delete Tcl command" ao destruir a janela raiz.
    def pendentes():
        return set(tk_root.tk.splitlist(tk_root.tk.call("after", "info")))

    antes = pendentes()
    window = App(tk_root)
    window._flash("aviso")  # agenda o aviso curto
    window._finish()  # agenda a atualização de botões de 50 ms
    assert pendentes() != antes  # o app agendou coisas na raiz
    assert tk_root.bind("<Control-s>") != ""

    window.destroy()

    assert pendentes() == antes
    assert tk_root.bind("<Control-s>") == ""
    # Todo comando que a raiz acha que tem precisa existir de fato no Tcl; senão destruir a raiz
    # estoura. (_tclCommands é interno do tkinter, mas é exatamente o que quebrava.)
    fantasmas = [
        name for name in tk_root._tclCommands or () if not tk_root.tk.call("info", "commands", name)
    ]
    assert fantasmas == []


# ---- tela e lista ----


def test_tela_inicial_so_deixa_adicionar_arquivos(app):
    assert state(app.start_button) == "disabled"
    assert state(app.cancel_button) == "disabled"
    assert state(app.open_button) == "disabled"
    assert state(app.copy_button) == "disabled"
    assert state(app.save_button) == "disabled"
    assert state(app.text) == "disabled"
    assert state(app.add_button) == "normal"
    assert app.language.get() == "Português"


def test_adicionar_video_e_audio_habilita_transcrever(app):
    app.add_files([Path("C:/aulas/aula1.mp4"), Path("C:/aulas/podcast.mp3")])
    assert app.listbox.get(0, "end") == ("aula1.mp4", "podcast.mp3")
    assert state(app.start_button) == "normal"


def test_nao_duplica_e_limpa_a_lista(app):
    app.add_files([Path("a.mp4"), Path("a.mp4")])
    assert app.listbox.size() == 1
    app.clear_files()
    assert app.listbox.size() == 0
    assert state(app.start_button) == "disabled"


# ---- progresso ----


def test_barra_e_texto_acompanham_o_progresso(app):
    app.add_files([Path("aula1.mp4")])
    app._handle("file_start", (1, 2, Path("aula1.mp4")))
    assert "Arquivo 1 de 2: aula1.mp4" in app.current_label["text"]
    app._handle("progress", Progress(50, 100, 10, 10))
    assert float(app.progress_bar["value"]) == 50.0
    assert "50%" in app.progress_label["text"]
    assert "faltam" in app.progress_label["text"]


def test_mostra_calculando_enquanto_nao_ha_estimativa(app):
    app._handle("progress", Progress(1, 100, 2, None))
    assert "calculando" in app.progress_label["text"]


# ---- texto na janela ----


def test_texto_aparece_ao_vivo_e_so_depois_fica_editavel(app, tmp_path):
    media = tmp_path / "aula.mp4"
    media.write_bytes(b"x")
    app.add_files([media])
    app._handle("file_start", (1, 1, media))
    app._handle("text", (media, "Bom dia."))
    app._handle("text", (media, " Vamos começar."))
    app._handle("text", (media, "\n\nNovo parágrafo."))

    assert content(app) == "Bom dia. Vamos começar.\n\nNovo parágrafo."
    assert state(app.text) == "disabled"  # enquanto transcreve, ninguém edita
    assert app.listbox.get(0) == "… aula.mp4"

    result = TranscriptionResult(tmp_path / "aula.txt", tmp_path / "aula.srt", 2, False, 1.0)
    app._handle("file_done", (media, result))
    assert state(app.text) == "normal"
    assert app.listbox.get(0) == "✓ aula.mp4"
    assert state(app.copy_button) == "normal"


def test_editar_marca_como_alterado_e_salvar_grava_no_txt(app, tmp_path):
    media = run_file(app, tmp_path, "aula.mp4", ["Bom dia.", "Vamos começar."])
    assert state(app.save_button) == "disabled"

    edit(app, "\nTexto novo.")

    assert media in app.dirty
    assert state(app.save_button) == "normal"
    assert app.listbox.get(0) == "✓ aula.mp4  (alterado)"

    app.save_current()

    saved = (tmp_path / "aula.txt").read_text(encoding="utf-8")
    assert saved == "Bom dia.\nVamos começar.\nTexto novo.\n"
    assert not app.dirty
    assert state(app.save_button) == "disabled"
    assert "aula.txt e aula.srt atualizados" in app.editor_note["text"]


def test_salvar_atualiza_tambem_a_legenda_srt(app, tmp_path):
    run_file(app, tmp_path, "aula.mp4", ["Bom dia.", "Vamos começar.", "Ruído."])
    app.text.delete("1.0", "1.7")  # troca "Bom dia" (sem o ponto) por outra coisa
    app.text.insert("1.0", "Olá, Guvon")
    app.text.delete("2.end", "end")  # apaga a linha do ruído (a última)
    app.update()

    app.save_current()

    assert srt_texts(tmp_path, "aula") == ["Olá, Guvon.", "Vamos começar."]
    srt = (tmp_path / "aula.srt").read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:05,000" in srt  # horário do primeiro trecho preservado
    assert "00:00:05,000 --> 00:00:10,000" in srt  # o segundo manteve o dele


def test_duas_edicoes_seguidas_partem_da_legenda_ja_salva(app, tmp_path):
    run_file(app, tmp_path, "aula.mp4", ["Um.", "Dois.", "Três."])
    app.text.delete("1.end", "2.end")  # apaga "\nDois."
    app.update()
    app.save_current()
    edit(app, "\nQuatro.")
    app.save_current()
    # palavras novas entram no trecho da palavra anterior, com o horário dele
    assert srt_texts(tmp_path, "aula") == ["Um.", "Três. Quatro."]


def test_apagar_o_texto_vira_alteracao_que_pode_ser_salva(app, tmp_path):
    media = run_file(app, tmp_path, "aula.mp4", ["Bom dia.", "Vamos começar."])
    app.text.delete("1.0", "end")
    app.update()

    assert media in app.dirty
    assert state(app.copy_button) == "disabled"  # nada para copiar
    app.save_current()
    assert (tmp_path / "aula.txt").read_text(encoding="utf-8") == ""


def test_apagar_so_uma_linha(app, tmp_path):
    run_file(app, tmp_path, "aula.mp4", ["Bom dia.", "Ruído.", "Vamos começar."])
    app.text.delete("2.0", "3.0")  # linha 2 inteira
    app.update()
    app.save_current()
    assert (tmp_path / "aula.txt").read_text(encoding="utf-8") == "Bom dia.\nVamos começar.\n"


def test_copiar_tudo_vai_para_a_area_de_transferencia(app, tmp_path):
    run_file(app, tmp_path, "aula.mp4", ["Bom dia.", "Vamos começar."])
    edit(app, "\nExtra.")
    app.copy_all()
    try:
        copied = app.root.clipboard_get()
    except tk.TclError:
        pytest.skip("área de transferência indisponível")
    assert copied == "Bom dia.\nVamos começar.\nExtra."  # copia o que está na tela
    assert "copiado" in app.editor_note["text"]


def test_trocar_de_arquivo_mostra_o_texto_de_cada_um_e_guarda_as_edicoes(app, tmp_path):
    first = run_file(app, tmp_path, "um.mp4", ["Primeiro."])
    second = run_file(app, tmp_path, "dois.mp3", ["Segundo."])
    assert app.displayed == second

    select(app, 0)
    assert content(app) == "Primeiro."
    edit(app, "\nEditado.")

    select(app, 1)
    assert content(app) == "Segundo."
    assert second not in app.dirty

    select(app, 0)
    assert content(app) == "Primeiro.\nEditado."  # a edição de cada arquivo fica guardada
    assert first in app.dirty


def test_editar_um_arquivo_nao_marca_o_outro(app, tmp_path):
    first = run_file(app, tmp_path, "um.mp4", ["Primeiro."])
    second = run_file(app, tmp_path, "dois.mp3", ["Segundo."])
    select(app, 0)
    edit(app, "x")
    assert app.dirty == {first}
    assert second not in app.dirty


def test_desfazer_nao_traz_de_volta_o_texto_do_arquivo_anterior(app, tmp_path):
    run_file(app, tmp_path, "um.mp4", ["Primeiro."])
    run_file(app, tmp_path, "dois.mp3", ["Segundo."])
    select(app, 0)
    select(app, 1)
    assert not app.text.edit("canundo")  # histórico zerado na troca
    assert content(app) == "Segundo."


# ---- abas com ícone (uma por transcrição) ----


def chip_texts(app: App) -> list[str]:
    return [str(button["text"]) for button in app.chip_buttons]


def test_sem_transcricoes_nao_ha_abas(app):
    app.add_files([Path("a.mp4")])
    assert app.chip_buttons == []


def test_cada_transcricao_ganha_uma_aba_com_icone_de_video_ou_audio(app, tmp_path):
    run_file(app, tmp_path, "aula.mp4", ["Um."])
    run_file(app, tmp_path, "zap.ogg", ["Dois."])
    assert chip_texts(app) == ["▶ aula.mp4", "♪ zap.ogg"]


def test_clicar_na_aba_troca_o_texto_e_marca_a_aba_atual(app, tmp_path):
    first = run_file(app, tmp_path, "aula.mp4", ["Primeiro."])
    second = run_file(app, tmp_path, "zap.ogg", ["Segundo."])
    assert app.view_var.get() == str(second)  # a mais recente está na tela

    app.chip_buttons[0].invoke()
    assert content(app) == "Primeiro."
    assert app.view_var.get() == str(first)
    assert app.listbox.curselection() == (0,)  # a lista de cima acompanha

    select(app, 1)  # e o contrário: clicar na lista marca a aba
    assert app.view_var.get() == str(second)


def test_aba_mostra_que_esta_transcrevendo_e_que_ha_alteracao_nao_salva(app, tmp_path):
    media = tmp_path / "aula.mp4"
    media.write_bytes(b"x")
    app.add_files([media])
    app._handle("file_start", (1, 1, media))
    assert chip_texts(app) == ["▶ aula.mp4  …"]

    result = TranscriptionResult(tmp_path / "aula.txt", tmp_path / "aula.srt", 0, False, 1.0)
    app._handle("file_done", (media, result))
    assert chip_texts(app) == ["▶ aula.mp4"]
    edit(app, "x")
    assert chip_texts(app) == ["▶ aula.mp4  ●"]


def test_nome_muito_grande_e_cortado_na_aba(app, tmp_path):
    run_file(app, tmp_path, "a" * 60 + ".mp4", ["Um."])
    text = chip_texts(app)[0]
    assert text.startswith("▶ " + "a" * 27 + "…")
    assert len(text) < 40


def test_limpar_lista_remove_as_abas(app, tmp_path):
    run_file(app, tmp_path, "aula.mp4", ["Um."])
    app.clear_files()
    assert app.chip_buttons == []


# ---- abrir a pasta da transcrição mostrada ----


def test_abrir_pasta_seleciona_o_txt_da_transcricao_mostrada(app, tmp_path, monkeypatch):
    primeira = tmp_path / "um"
    segunda = tmp_path / "dois"
    primeira.mkdir()
    segunda.mkdir()
    run_file(app, primeira, "aula.mp4", ["Um."])
    run_file(app, segunda, "zap.ogg", ["Dois."])
    chamadas = []
    monkeypatch.setattr(gui.subprocess, "Popen", lambda args: chamadas.append(args))

    app.chip_buttons[0].invoke()
    app.open_folder()
    app.chip_buttons[1].invoke()
    app.open_folder()

    # cada clique abre a pasta do arquivo que está na tela, não a do último transcrito
    assert chamadas == [
        ["explorer", "/select,", str(primeira / "aula.txt")],
        ["explorer", "/select,", str(segunda / "zap.txt")],
    ]


def test_abrir_pasta_desligado_quando_nao_ha_transcricao_na_tela(app, tmp_path, monkeypatch):
    assert state(app.open_button) == "disabled"
    app.add_files([tmp_path / "pendente.mp4"])
    select(app, 0)
    assert state(app.open_button) == "disabled"
    chamadas = []
    monkeypatch.setattr(gui.subprocess, "Popen", lambda args: chamadas.append(args))
    app.open_folder()
    assert chamadas == []


def test_abrir_pasta_quando_o_txt_foi_apagado_abre_so_a_pasta(app, tmp_path, monkeypatch):
    run_file(app, tmp_path, "aula.mp4", ["Um."])
    (tmp_path / "aula.txt").unlink()
    abertos = []
    monkeypatch.setattr(gui.os, "startfile", abertos.append, raising=False)
    monkeypatch.setattr(gui.subprocess, "Popen", lambda args: pytest.fail("não devia"))
    app.open_folder()
    assert abertos == [tmp_path]


# ---- proteção contra perder alterações ----


def test_limpar_lista_com_alteracoes_pergunta_antes(app, tmp_path, monkeypatch):
    run_file(app, tmp_path, "aula.mp4", ["Bom dia."])
    edit(app, "x")

    perguntas = []
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a: perguntas.append(a) or False)
    app.clear_files()
    assert len(perguntas) == 1
    assert app.listbox.size() == 1  # disse "não": nada mudou

    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a: True)
    app.clear_files()
    assert app.listbox.size() == 0
    assert content(app) == ""
    assert not app.dirty


def test_fechar_com_alteracoes_pergunta_antes(app, tmp_path, monkeypatch):
    run_file(app, tmp_path, "aula.mp4", ["Bom dia."])
    edit(app, "x")
    fechou = []
    monkeypatch.setattr(app.root, "destroy", lambda: fechou.append(True))

    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a: False)
    app.on_close()
    assert not fechou

    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a: True)
    app.on_close()
    assert fechou


def test_fechar_sem_alteracoes_nao_pergunta(app, tmp_path, monkeypatch):
    run_file(app, tmp_path, "aula.mp4", ["Bom dia."])
    fechou = []
    monkeypatch.setattr(app.root, "destroy", lambda: fechou.append(True))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a: pytest.fail("não devia perguntar"))
    app.on_close()
    assert fechou


def test_salvar_com_erro_avisa_e_mantem_como_alterado(app, tmp_path, monkeypatch):
    media = run_file(app, tmp_path, "aula.mp4", ["Bom dia."])
    edit(app, "x")
    erros = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, msg: erros.append(msg))

    def falha(result, text):
        raise PermissionError("sem permissão")

    monkeypatch.setattr(gui.engine, "save_edits", falha)
    app.save_current()
    assert len(erros) == 1 and "sem permissão" in erros[0]
    assert media in app.dirty


# ---- fluxo completo com thread e motor falso ----


def fake_engine(monkeypatch, tmp_path, calls=None, fail=()):
    monkeypatch.setattr(gui.engine, "load_model", lambda: LoadedModel(object(), "teste"))

    def fake_transcribe(model, path, *, language, on_progress, on_text, cancel):
        if calls is not None:
            calls.append(path.name)
        if path.name in fail:
            raise ValueError("arquivo corrompido")
        assert language == "pt"
        on_text("Linha um.")
        on_progress(Progress(5, 10, 6, 6))
        on_text(" Linha dois.")
        on_progress(Progress(10, 10, 12, 0.0))
        return TranscriptionResult(
            tmp_path / f"{path.stem}.txt", tmp_path / f"{path.stem}.srt", 2, False, 12
        )

    monkeypatch.setattr(gui.engine, "transcribe_file", fake_transcribe)


def test_fluxo_completo_mostra_o_texto_na_janela(app, monkeypatch, tmp_path, avisos):
    media = tmp_path / "aula.mp4"
    media.write_bytes(b"x")
    fake_engine(monkeypatch, tmp_path)

    app.add_files([media])
    app.start()
    wait_for_worker(app)
    drain(app)

    assert float(app.progress_bar["value"]) == 100.0
    assert "Pronto: 1 arquivo" in app.current_label["text"]
    assert app.device_label["text"] == "Rodando em: teste"
    assert content(app) == "Linha um. Linha dois."
    assert state(app.text) == "normal"
    assert state(app.open_button) == "normal"
    assert [titulo for titulo, _ in avisos] == ["Transcrição concluída"]  # avisou ao terminar


def test_erro_em_um_arquivo_nao_derruba_a_fila(app, monkeypatch, tmp_path, avisos):
    ruim, bom = tmp_path / "ruim.mp4", tmp_path / "bom.mp3"
    for path in (ruim, bom):
        path.write_bytes(b"x")
    erros = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, msg: erros.append(msg))
    fake_engine(monkeypatch, tmp_path, fail={"ruim.mp4"})

    app.add_files([ruim, bom])
    app.start()
    wait_for_worker(app)
    drain(app)

    assert len(erros) == 1 and "arquivo corrompido" in erros[0]
    assert "Pronto: 1 arquivo" in app.current_label["text"]
    assert "1 com erro" in app.current_label["text"]
    assert app.listbox.get(1) == "✓ bom.mp3"
    assert app.listbox.get(0) == "ruim.mp4"  # continua pendente: dá para tentar de novo
    assert "1 arquivo(s) com erro" in avisos[0][1]


def test_transcrever_de_novo_so_pega_os_arquivos_pendentes(app, monkeypatch, tmp_path):
    chamados = []
    fake_engine(monkeypatch, tmp_path, calls=chamados)
    primeiro, segundo = tmp_path / "um.mp4", tmp_path / "dois.mp3"
    for path in (primeiro, segundo):
        path.write_bytes(b"x")

    app.add_files([primeiro])
    app.start()
    wait_for_worker(app)
    drain(app)
    edit(app, "minha edição")  # não pode ser perdida por uma nova rodada

    app.add_files([segundo])
    app.start()
    wait_for_worker(app)
    drain(app)

    assert chamados == ["um.mp4", "dois.mp3"]  # o primeiro não foi refeito
    assert primeiro in app.dirty
    select(app, 0)
    assert content(app).endswith("minha edição")


# ---- link do YouTube ----


def fake_downloader(tmp_path: Path, calls: list):
    def download_audio(url, folder, *, on_progress, cancel):
        calls.append((url, folder))
        on_progress(DownloadProgress(50, 100, 5))
        return DownloadedAudio(tmp_path / "Aula [abc].m4a", "Aula")

    return download_audio


def paste_link(app: App, text: str) -> None:
    app.url_entry.delete(0, "end")
    app.url_entry.insert(0, text)
    app.add_link()


def test_link_valido_baixa_o_audio_e_poe_na_fila(app, tmp_path):
    calls: list = []
    app.download_audio = fake_downloader(tmp_path, calls)

    paste_link(app, "youtu.be/abc")
    wait_for_worker(app)
    drain(app)

    assert calls == [("https://youtu.be/abc", app.download_folder)]
    assert app.files == [tmp_path / "Aula [abc].m4a"]
    assert app.listbox.get(0, "end") == ("Aula [abc].m4a",)
    assert "Áudio baixado: Aula" in app.current_label["text"]
    assert app.url_entry.get() == ""  # campo limpo para o próximo link
    assert state(app.start_button) == "normal"  # pronto para transcrever


def test_botoes_de_arquivo_ficam_juntos_apesar_do_campo_de_link(app):
    # Regressão: com os botões na mesma grade do campo de link (largo), as colunas esticavam
    # e "Adicionar arquivos" e "Limpar lista" ficavam longe um do outro.
    app.update_idletasks()
    quadro = app.add_button.master
    assert quadro is app.clear_button.master
    soma = app.add_button.winfo_reqwidth() + app.clear_button.winfo_reqwidth()
    assert quadro.winfo_reqwidth() <= soma + 20
    assert quadro.winfo_reqwidth() < app.url_entry.master.winfo_reqwidth()


def test_download_concluido_abre_aviso_dizendo_para_clicar_em_transcrever(
    app, tmp_path, avisos, monkeypatch
):
    visto: dict = {}

    def aviso(*args):
        # o que a tela já mostra no instante em que o aviso abre
        visto["arquivos"] = list(app.files)
        visto["rotulo"] = app.current_label["text"]
        avisos.append(args)

    monkeypatch.setattr(gui.messagebox, "showinfo", aviso)
    app.download_audio = fake_downloader(tmp_path, [])

    paste_link(app, "youtu.be/abc")
    wait_for_worker(app)
    drain(app)

    assert len(avisos) == 1
    titulo, mensagem = avisos[0]
    assert titulo == "Download concluído"
    assert "Aula" in mensagem  # diz qual áudio acabou de baixar
    assert "clique" in mensagem.lower() and "Transcrever" in mensagem
    assert visto["arquivos"] == [tmp_path / "Aula [abc].m4a"]  # o arquivo já está na fila
    assert "Áudio baixado" in visto["rotulo"]


def test_link_baixado_vai_para_a_mesma_fila_dos_arquivos(app, tmp_path):
    app.download_audio = fake_downloader(tmp_path, [])
    app.add_files([Path("C:/aulas/aula1.mp4")])

    paste_link(app, "youtu.be/abc")
    wait_for_worker(app)
    drain(app)

    assert [path.name for path in app.files] == ["aula1.mp4", "Aula [abc].m4a"]


def test_barra_acompanha_o_download(app):
    app._handle("dl_start", None)
    assert "Baixando" in app.current_label["text"]
    app._handle("dl_progress", DownloadProgress(50, 100, 5))
    assert float(app.progress_bar["value"]) == 50.0
    assert "50%" in app.progress_label["text"]


def test_durante_o_download_os_controles_ficam_travados(app, tmp_path):
    liberar = threading.Event()

    def devagar(url, folder, *, on_progress, cancel):
        liberar.wait(timeout=30)
        return DownloadedAudio(tmp_path / "a.m4a", "A")

    app.download_audio = devagar
    paste_link(app, "youtu.be/abc")
    try:
        assert state(app.link_button) == "disabled"
        assert state(app.url_entry) == "disabled"
        assert state(app.add_button) == "disabled"
        assert state(app.cancel_button) == "normal"  # dá para cancelar o download
    finally:
        liberar.set()
        wait_for_worker(app)
        drain(app)


def test_link_nao_aceito_avisa_e_nao_baixa(app, monkeypatch):
    avisos: list = []
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda *a: avisos.append(a))
    app.download_audio = lambda *a, **k: pytest.fail("não devia baixar")

    paste_link(app, "https://vimeo.com/123")

    assert len(avisos) == 1 and "YouTube" in avisos[0][1]
    assert app.worker is None
    assert app.files == []


def test_erro_de_download_mostra_mensagem_e_libera_a_tela(app, monkeypatch, avisos):
    erros: list = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a: erros.append(a))

    def falha(url, folder, *, on_progress, cancel):
        raise DownloadError("Vídeo indisponível")

    app.download_audio = falha
    paste_link(app, "youtu.be/abc")
    wait_for_worker(app)
    drain(app)

    assert erros and "Vídeo indisponível" in erros[0][1]
    assert app.files == []
    assert state(app.link_button) == "normal"
    assert avisos == []  # falhou: não há "download concluído" para avisar


def test_cancelar_o_download_nao_mostra_erro(app, monkeypatch, avisos):
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a: pytest.fail("não é erro"))

    def cancelado(url, folder, *, on_progress, cancel):
        raise DownloadCancelled

    app.download_audio = cancelado
    paste_link(app, "youtu.be/abc")
    wait_for_worker(app)
    drain(app)

    assert app.current_label["text"] == "Download cancelado."
    assert app.files == []
    assert avisos == []


# ---- avisos em janela ----


def escolher(monkeypatch, *names: str) -> None:
    """Faz o seletor de arquivos devolver `names`, como se o usuário os tivesse escolhido."""
    monkeypatch.setattr(gui.filedialog, "askopenfilenames", lambda **kwargs: names)


def test_adicionar_um_arquivo_avisa_para_clicar_em_transcrever(app, avisos, monkeypatch):
    escolher(monkeypatch, "C:/aulas/aula1.mp4")

    app.choose_files()

    assert app.files == [Path("C:/aulas/aula1.mp4")]
    assert len(avisos) == 1
    titulo, mensagem = avisos[0]
    assert titulo == "Arquivos adicionados"
    assert "aula1.mp4" in mensagem
    assert "Transcrever" in mensagem


def test_adicionar_varios_arquivos_avisa_a_quantidade(app, avisos, monkeypatch):
    escolher(monkeypatch, "C:/aulas/a.mp4", "C:/aulas/b.mp3", "C:/aulas/c.wav")

    app.choose_files()

    assert len(avisos) == 1  # um aviso só, e não um por arquivo
    assert "3 arquivos foram adicionados" in avisos[0][1]
    assert "Transcrever" in avisos[0][1]


def test_nao_avisa_se_nada_foi_escolhido_ou_se_ja_estava_na_lista(app, avisos, monkeypatch):
    escolher(monkeypatch)  # janela de escolha fechada sem escolher nada
    app.choose_files()
    app.add_files([Path("C:/aulas/a.mp4")])
    escolher(monkeypatch, "C:/aulas/a.mp4")  # o mesmo arquivo de novo
    app.choose_files()

    assert avisos == []
    assert app.files == [Path("C:/aulas/a.mp4")]


def test_add_files_devolve_so_o_que_entrou_agora(app, avisos):
    assert app.add_files([Path("a.mp4"), Path("a.mp4"), Path("b.mp3")]) == [
        Path("a.mp4"),
        Path("b.mp3"),
    ]
    assert app.add_files([Path("a.mp4"), Path("c.wav")]) == [Path("c.wav")]
    assert avisos == []  # o aviso é do seletor de arquivos; o download tem o dele


def test_fim_da_transcricao_avisa_que_acabou_e_o_que_fazer(app, avisos):
    app.saved, app.failed = 2, 0

    app._handle("finished", None)

    assert len(avisos) == 1
    titulo, mensagem = avisos[0]
    assert titulo == "Transcrição concluída"
    assert "2 arquivo(s) transcrito(s)" in mensagem
    assert "Revise" in mensagem and "Abrir pasta" in mensagem
    assert "com erro" not in mensagem


def test_fim_da_transcricao_com_erros_conta_os_que_falharam(app, avisos):
    app.saved, app.failed = 1, 2

    app._handle("finished", None)

    assert "1 arquivo(s) transcrito(s)" in avisos[0][1]
    assert "2 arquivo(s) com erro" in avisos[0][1]


def test_fim_sem_nenhum_sucesso_nao_diz_que_esta_pronto(app, avisos):
    app.saved, app.failed = 0, 2  # os erros já avisaram um a um

    app._handle("finished", None)

    assert avisos == []


def test_cancelar_a_transcricao_avisa_que_o_feito_ficou_salvo(app, avisos):
    app.saved, app.failed = 1, 0
    app.cancel_event.set()

    app._handle("finished", None)

    assert len(avisos) == 1
    assert avisos[0][0] == "Transcrição cancelada"
    assert "ficou salvo" in avisos[0][1]


# ---- reunião (identificar quem fala) ----

TURNS = (
    Turn(0, 0.5, 3.0, "Bom dia, pessoal."),
    Turn(1, 5.0, 8.0, "Oi, tudo bem?"),
    Turn(0, 9.0, 12.0, "Vamos começar."),
)
TEXTO_REUNIAO = (
    "Falante 1: Bom dia, pessoal.\n\nFalante 2: Oi, tudo bem?\n\nFalante 1: Vamos começar."
)


def meeting_result(tmp_path: Path, stem: str = "reuniao") -> MeetingResult:
    vazio = MeetingResult(tmp_path / f"{stem}.txt", tmp_path / f"{stem}.srt", (), False, 1.0)
    return save_meeting(vazio, TURNS, {})  # grava .txt e .srt de verdade


def run_meeting(app: App, tmp_path: Path, name: str = "reuniao.mp4", count: int = 2) -> Path:
    """Simula, sem thread, o que a thread de trabalho manda ao terminar uma reunião."""
    media = tmp_path / name
    media.write_bytes(b"x")
    app.add_files([media])
    app._handle("file_start", (1, 1, media))
    app._handle("text", (media, "texto corrido, ainda sem falantes"))
    app._handle("meeting_done", (media, count, meeting_result(tmp_path, media.stem)))
    return media


def liga_reuniao(app: App, monkeypatch, aceita: bool = True) -> list:
    """Clica em 'Reunião com várias pessoas' e responde ao aviso de consentimento."""
    perguntas: list = []
    monkeypatch.setattr(gui.messagebox, "askokcancel", lambda *a: perguntas.append(a) or aceita)
    app.meeting_check.invoke()
    return perguntas


def set_participants(app: App, value: str) -> None:
    app.speakers_spin.configure(state="normal")
    app.speakers_spin.delete(0, "end")
    app.speakers_spin.insert(0, value)
    app._refresh_buttons()


def test_reuniao_comeca_desligada(app):
    assert not app.meeting_enabled
    assert state(app.speakers_spin) == "disabled"
    assert app.speakers_spin.get() == "2"  # nunca uma caixa em branco


def test_ligar_reuniao_mostra_o_aviso_de_consentimento_uma_vez(app, monkeypatch):
    perguntas = liga_reuniao(app, monkeypatch)
    assert len(perguntas) == 1
    assert "consentimento" in perguntas[0][1] and "LGPD" in perguntas[0][1]
    assert app.meeting_enabled
    assert state(app.speakers_spin) == "readonly"
    app.meeting_check.invoke()  # desliga
    assert state(app.speakers_spin) == "disabled"
    app.meeting_check.invoke()  # liga de novo: não pergunta outra vez
    assert len(perguntas) == 1
    assert app.meeting_enabled


def test_recusar_o_consentimento_desliga_a_reuniao(app, monkeypatch):
    liga_reuniao(app, monkeypatch, aceita=False)
    assert not app.meeting_enabled
    assert state(app.speakers_spin) == "disabled"
    assert not app.consent_given


def test_numero_de_participantes_fica_entre_2_e_12(app):
    for escrito, esperado in (("3", 3), ("99", 12), ("0", 2), ("abc", 2), ("", 2)):
        set_participants(app, escrito)
        assert app._participants() == esperado


def test_transcrever_reuniao_usa_o_motor_de_reuniao_com_o_numero_informado(
    app, monkeypatch, tmp_path
):
    media = tmp_path / "reuniao.mp4"
    media.write_bytes(b"x")
    chamadas: dict = {}

    def ensure_models(folder, *, on_progress, cancel):
        chamadas["folder"] = folder
        on_progress(SEGMENTATION, DownloadProgress(5, 10, None))
        return {"segmentation": Path("seg.onnx"), "embedding": Path("emb.onnx")}

    def fake_meeting(
        model, path, *, num_speakers, diarizer, language, on_progress, on_text, cancel
    ):
        chamadas.update(num_speakers=num_speakers, diarizer=diarizer, language=language)
        on_text("texto corrido")
        on_progress(PHASE_TRANSCRIBING, 1.0)
        on_progress(PHASE_DIARIZING, 1.0)
        return meeting_result(tmp_path, path.stem)

    def nao_deve_ser_chamado(*args, **kwargs):
        raise AssertionError("o motor comum não deveria rodar numa reunião")

    fake_engine(monkeypatch, tmp_path)
    monkeypatch.setattr(gui.engine, "transcribe_file", nao_deve_ser_chamado)
    app.ensure_models = ensure_models
    app.make_diarizer = lambda seg, emb: ("diarizador", seg.name, emb.name)
    app.transcribe_meeting = fake_meeting

    liga_reuniao(app, monkeypatch)
    set_participants(app, "3")
    app.add_files([media])
    app.start()
    wait_for_worker(app)
    drain(app)

    assert chamadas["num_speakers"] == 3
    assert chamadas["language"] == "pt"
    assert chamadas["diarizer"] == ("diarizador", "seg.onnx", "emb.onnx")
    assert chamadas["folder"].name == "models"
    assert content(app) == TEXTO_REUNIAO
    assert "Pronto: 1 arquivo" in app.current_label["text"]
    assert media in app.meetings
    assert app.editor_note["text"] == gui.MEETING_HINT


def test_sem_marcar_reuniao_o_motor_comum_continua_sendo_usado(app, monkeypatch, tmp_path):
    media = tmp_path / "aula.mp4"
    media.write_bytes(b"x")
    chamados: list = []
    fake_engine(monkeypatch, tmp_path, calls=chamados)

    def nao_deve_ser_chamado(*args, **kwargs):
        raise AssertionError("não é reunião")

    app.transcribe_meeting = nao_deve_ser_chamado
    app.ensure_models = nao_deve_ser_chamado
    app.add_files([media])
    app.start()
    wait_for_worker(app)
    drain(app)
    assert chamados == ["aula.mp4"]
    assert media not in app.meetings


def test_progresso_mostra_as_duas_etapas(app):
    app._handle("meeting_progress", (PHASE_TRANSCRIBING, 0.4))
    assert "Etapa 1 de 2" in app.progress_label["text"]
    assert "40%" in app.progress_label["text"]
    assert float(app.progress_bar["value"]) == 40.0
    app._handle("meeting_progress", (PHASE_DIARIZING, 0.75))
    assert "Etapa 2 de 2" in app.progress_label["text"]
    assert float(app.progress_bar["value"]) == 75.0


def test_baixar_modelos_de_voz_mostra_progresso(app):
    app._handle("model_progress", (SEGMENTATION, DownloadProgress(5_000_000, 10_000_000, None)))
    assert "segmentação" in app.current_label["text"]
    assert float(app.progress_bar["value"]) == 50.0


def test_reuniao_mostra_nomes_coloridos_e_so_leitura(app, tmp_path):
    run_meeting(app, tmp_path)
    assert content(app) == TEXTO_REUNIAO
    assert state(app.text) == "disabled"  # nomes e trechos mudam pelos controles próprios
    tags = app.text.tag_names("1.0")
    assert "turn0" in tags and "spk0" in tags and "speaker_name" in tags
    assert "spk1" in app.text.tag_names("3.0")
    assert str(app.text.tag_cget("spk0", "foreground")) == gui.SPEAKER_COLORS[0]
    assert app.buffers[next(iter(app.meetings))] == TEXTO_REUNIAO  # 'Copiar tudo' copia isto


def test_dica_da_tela_muda_para_reuniao(app, tmp_path):
    run_meeting(app, tmp_path)
    assert app.editor_note["text"] == gui.MEETING_HINT


def test_painel_de_nomes_so_aparece_para_reuniao(app, tmp_path):
    comum = run_file(app, tmp_path, "aula.mp4", ["Linha um."])
    assert app.names_frame.winfo_manager() == ""
    reuniao = run_meeting(app, tmp_path)
    assert app.names_frame.winfo_manager() == "grid"
    assert sorted(app.name_entries) == [0, 1]
    app._on_chip(comum)
    assert app.names_frame.winfo_manager() == ""
    assert app.editor_note["text"] == gui.EDITOR_HINT
    app._on_chip(reuniao)
    assert app.names_frame.winfo_manager() == "grid"


def test_painel_de_nomes_tem_um_campo_por_participante_informado(app, tmp_path):
    run_meeting(app, tmp_path, count=4)  # 4 informados, só 2 apareceram nos trechos
    assert sorted(app.name_entries) == [0, 1, 2, 3]


def test_renomear_falantes_atualiza_tela_txt_e_srt(app, tmp_path):
    media = run_meeting(app, tmp_path)
    app.name_entries[0].insert(0, "Bruno")
    app.name_entries[1].insert(0, "  Paula ")
    app.apply_names()

    esperado = "Bruno: Bom dia, pessoal.\n\nPaula: Oi, tudo bem?\n\nBruno: Vamos começar."
    assert content(app) == esperado
    assert (tmp_path / "reuniao.txt").read_text(encoding="utf-8") == esperado + "\n"
    srt = (tmp_path / "reuniao.srt").read_text(encoding="utf-8")
    assert "Bruno: Bom dia, pessoal." in srt and "Paula: Oi, tudo bem?" in srt
    assert "Falante" not in srt
    assert app.speaker_names[media] == {0: "Bruno", 1: "Paula"}
    assert app.buffers[media] == esperado
    assert app.name_entries[0].get() == "Bruno"  # o painel é refeito com os nomes dados


def test_nome_apagado_volta_para_falante_numero(app, tmp_path):
    run_meeting(app, tmp_path)
    app.name_entries[0].insert(0, "Bruno")
    app.apply_names()
    app.name_entries[0].delete(0, "end")
    app.apply_names()
    assert content(app).startswith("Falante 1: Bom dia")


def test_corrigir_o_falante_de_um_trecho_junta_com_os_vizinhos_e_regrava(app, tmp_path):
    media = run_meeting(app, tmp_path)
    app.reassign_turn(media, 1, 0)  # o trecho do meio era do Falante 1
    esperado = "Falante 1: Bom dia, pessoal. Oi, tudo bem? Vamos começar."
    assert content(app) == esperado
    assert (tmp_path / "reuniao.txt").read_text(encoding="utf-8") == esperado + "\n"
    assert "Falante 2" not in (tmp_path / "reuniao.srt").read_text(encoding="utf-8")
    assert len(app.meetings[media].turns) == 1


def test_trocar_o_falante_para_outra_pessoa_mantem_os_trechos(app, tmp_path):
    media = run_meeting(app, tmp_path, count=3)
    app.reassign_turn(media, 2, 2)
    assert content(app).endswith("Falante 3: Vamos começar.")
    assert len(app.meetings[media].turns) == 3


def test_o_trecho_sob_o_cursor_e_achado_pela_posicao(app, tmp_path):
    run_meeting(app, tmp_path)
    assert app._turn_at("1.0") == 0
    assert app._turn_at("1.end") == 0 or app._turn_at("1.5") == 0
    assert app._turn_at("3.2") == 1
    assert app._turn_at("2.0") is None  # a linha em branco entre trechos


def test_erro_ao_salvar_nomes_avisa_e_mantem_o_que_estava(app, tmp_path, monkeypatch):
    media = run_meeting(app, tmp_path)
    erros: list = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, msg: erros.append(msg))

    def falha(*args, **kwargs):
        raise OSError("disco cheio")

    monkeypatch.setattr(gui.meeting, "save_meeting", falha)
    app.name_entries[0].insert(0, "Bruno")
    app.apply_names()
    assert len(erros) == 1 and "disco cheio" in erros[0]
    assert content(app) == TEXTO_REUNIAO
    assert app.speaker_names[media] == {}


def test_cancelar_a_reuniao_nao_registra_resultado_e_continua_pendente(app, tmp_path, avisos):
    media = tmp_path / "reuniao.mp4"
    media.write_bytes(b"x")
    app.add_files([media])
    app._handle("file_start", (1, 1, media))
    app._handle("text", (media, "texto corrido"))
    app._handle("meeting_done", (media, 2, MeetingResult(media, media, (), True, 1.0)))
    app.cancel_event.set()
    app._finish()

    assert media not in app.results and media not in app.meetings
    assert app.listbox.get(0) == "reuniao.mp4"  # sem o ✓: dá para transcrever de novo
    assert state(app.start_button) == "normal"
    assert "não grava arquivos" in app.current_label["text"]
    assert "não grava arquivos" in avisos[0][1]
    assert content(app) == ""


def test_fim_da_reuniao_explica_como_nomear_e_corrigir(app, tmp_path, avisos):
    run_meeting(app, tmp_path)
    app.saved, app.failed, app.ran_meeting = 1, 0, True
    app._finish()
    assert "Troque" in avisos[0][1] and "botão direito" in avisos[0][1]


def test_durante_a_transcricao_a_opcao_de_reuniao_fica_travada(app, tmp_path):
    liberar = threading.Event()

    def devagar(url, folder, *, on_progress, cancel):
        liberar.wait(timeout=30)
        return DownloadedAudio(tmp_path / "a.m4a", "A")

    app.download_audio = devagar
    paste_link(app, "youtu.be/abc")  # qualquer trabalho em andamento trava as opções
    try:
        assert state(app.meeting_check) == "disabled"
        assert state(app.speakers_spin) == "disabled"
    finally:
        liberar.set()
        wait_for_worker(app)
        drain(app)


def test_limpar_a_lista_esquece_as_reunioes(app, tmp_path):
    run_meeting(app, tmp_path)
    app.clear_files()
    assert not app.meetings and not app.speaker_names and not app.speaker_counts
    assert app.names_frame.winfo_manager() == ""
    assert content(app) == ""
