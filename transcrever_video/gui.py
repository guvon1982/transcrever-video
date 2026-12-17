"""Janela do app (tkinter). A transcrição roda numa thread; a janela só desenha."""

import ctypes
import os
import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import download, engine, meeting, models, speakers
from .media import file_dialog_types, is_audio
from .progress import Progress, describe
from .taskbar import set_app_identity, set_window_icon

LANGUAGES = {
    "Português": "pt",
    "Inglês": "en",
    "Espanhol": "es",
    "Detectar automaticamente": None,
}
POLL_MS = 100  # de quanto em quanto tempo a janela olha as mensagens da thread
FLASH_MS = 3000  # quanto tempo um aviso curto ("Copiado!") fica na tela
CHIP_NAME_MAX = 28  # nomes maiores são cortados nas abas
ICON_VIDEO = "▶"
ICON_AUDIO = "♪"
EDITOR_HINT = (
    "Edite à vontade (Ctrl+Z desfaz, Ctrl+S salva). Para dividir ou juntar parágrafos, use "
    "Enter e Backspace. Ao salvar, o .txt e a legenda (.srt) são atualizados."
)
MEETING_HINT = (
    "Reunião: troque “Falante 1”, “Falante 2”… pelos nomes na área abaixo. Para corrigir quem "
    "falou num trecho, clique nele com o botão direito. Os arquivos são atualizados na hora."
)
MIN_PARTICIPANTS = 2
MAX_PARTICIPANTS = 12
NAMES_PER_ROW = 4
# cores legíveis em fundo branco, uma por falante (repetem a partir do 7º)
SPEAKER_COLORS = ("#1b5e9e", "#b04a00", "#2e7d32", "#8e24aa", "#00838f", "#b71c1c")
CONSENT_TEXT = (
    "Gravar e transcrever uma reunião pode exigir o consentimento de todos os participantes "
    "(LGPD).\n\nO áudio e o texto ficam só no seu computador: nada é enviado para a internet "
    "(só os modelos de voz são baixados, uma vez).\n\nContinuar?"
)


class App(ttk.Frame):
    def __init__(self, root: tk.Tk):
        super().__init__(root, padding=16)
        self.root = root
        self.files: list[Path] = []
        self.messages: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.loaded: engine.LoadedModel | None = None
        self.saved = 0
        self.failed = 0
        self.download_audio = download.download_audio  # os testes trocam por um falso
        self.download_folder = download.default_download_dir()
        # Reunião (identificar quem fala); os testes trocam os três por falsos.
        self.ensure_models = models.ensure_all
        self.make_diarizer = meeting.SherpaDiarizer
        self.transcribe_meeting = meeting.transcribe_meeting
        self.meetings: dict[Path, meeting.MeetingResult] = {}  # arquivos que são reunião
        self.speaker_names: dict[Path, dict[int, str]] = {}  # nomes dados pelo usuário
        self.speaker_counts: dict[Path, int] = {}  # participantes informados
        self.name_entries: dict[int, ttk.Entry] = {}
        self.consent_given = False  # o aviso de consentimento aparece uma vez por sessão
        self.meeting_cancelled = False
        self.ran_meeting = False
        # Estado do editor: o texto de cada arquivo, onde salvar e o que ficou sem salvar.
        self.buffers: dict[Path, str] = {}
        self.results: dict[Path, engine.TranscriptionResult] = {}
        self.dirty: set[Path] = set()
        self.displayed: Path | None = None  # arquivo cujo texto está na caixa
        self.transcribing: Path | None = None  # arquivo sendo transcrito agora
        self.chip_buttons: list[ttk.Radiobutton] = []  # as "abas", uma por transcrição
        self._chip_signature: list[tuple[str, str]] = []
        self._chip_layout_key: tuple = ()
        self._flash_job: str | None = None
        self._poll_job: str | None = None
        self._finish_job: str | None = None
        self._build()
        self.pack(fill="both", expand=True)
        self._poll_job = self.root.after(POLL_MS, self._poll)

    def destroy(self) -> None:
        """Desfaz o que o App deixou pendurado na janela raiz (agendamentos e o atalho Ctrl+S)."""
        # Cancela pelo mesmo objeto que agendou: o Tkinter guarda os comandos de cada um.
        if self._poll_job is not None:
            self.root.after_cancel(self._poll_job)
        for job in (self._flash_job, self._finish_job):
            if job is not None:
                self.after_cancel(job)
        self._poll_job = self._flash_job = self._finish_job = None
        self.root.unbind("<Control-s>")
        super().destroy()

    # ---- construção da tela ----

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(11, weight=1)  # a caixa de texto ocupa o espaço que sobrar

        ttk.Label(self, text="Arquivos de vídeo ou áudio:").grid(row=0, column=0, sticky="w")
        list_frame = ttk.Frame(self)
        list_frame.grid(row=1, column=0, sticky="nsew", pady=(4, 8))
        list_frame.columnconfigure(0, weight=1)
        # exportselection=False: sem isso, selecionar texto na caixa apaga a seleção da lista
        self.listbox = tk.Listbox(list_frame, height=4, activestyle="none", exportselection=False)
        self.listbox.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(list_frame, command=self.listbox.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        buttons = ttk.Frame(self)
        buttons.grid(row=2, column=0, sticky="w")
        # Os dois botões ficam num quadro só deles: se ficassem na mesma grade do campo de link,
        # as colunas esticariam até a largura do campo e os botões se afastariam.
        file_buttons = ttk.Frame(buttons)
        file_buttons.grid(row=0, column=0, sticky="w")
        self.add_button = ttk.Button(
            file_buttons, text="Adicionar arquivos…", command=self.choose_files
        )
        self.add_button.grid(row=0, column=0, padx=(0, 8))
        self.clear_button = ttk.Button(file_buttons, text="Limpar lista", command=self.clear_files)
        self.clear_button.grid(row=0, column=1)

        link = ttk.Frame(buttons)
        link.grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Label(link, text="Ou cole o link de um vídeo do YouTube:").grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        self.url_entry = ttk.Entry(link, width=58)
        self.url_entry.grid(row=1, column=0, padx=(0, 8), pady=(2, 0))
        self.url_entry.bind("<Return>", lambda _event: self.add_link())
        self.link_button = ttk.Button(link, text="Baixar áudio do link", command=self.add_link)
        self.link_button.grid(row=1, column=1, pady=(2, 0))

        options = ttk.Frame(self)
        options.grid(row=3, column=0, sticky="w", pady=10)
        ttk.Label(options, text="Idioma do áudio:").grid(row=0, column=0, padx=(0, 8))
        self.language = ttk.Combobox(options, values=list(LANGUAGES), state="readonly", width=24)
        self.language.current(0)
        self.language.grid(row=0, column=1, sticky="w")
        # A variável é a fonte da verdade: o ttk relê o valor dela a cada configure(), então
        # desmarcar só pelo estado do botão não dura.
        self.meeting_var = tk.BooleanVar(value=False)
        self.meeting_check = ttk.Checkbutton(
            options,
            text="Reunião com várias pessoas (identificar quem fala)",
            variable=self.meeting_var,
            command=self._on_meeting_toggle,
        )
        self.meeting_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(options, text="Quantos participantes:").grid(
            row=2, column=0, padx=(0, 8), pady=(4, 0), sticky="w"
        )
        self.speakers_spin = ttk.Spinbox(
            options, from_=MIN_PARTICIPANTS, to=MAX_PARTICIPANTS, width=4, state="readonly"
        )
        self.speakers_spin.set(MIN_PARTICIPANTS)  # sem isso a caixa aparece em branco
        self.speakers_spin.grid(row=2, column=1, pady=(4, 0), sticky="w")

        actions = ttk.Frame(self)
        actions.grid(row=4, column=0, sticky="w")
        self.start_button = ttk.Button(actions, text="Transcrever", command=self.start)
        self.start_button.grid(row=0, column=0, padx=(0, 8))
        self.cancel_button = ttk.Button(actions, text="Cancelar", command=self.cancel)
        self.cancel_button.grid(row=0, column=1)

        self.current_label = ttk.Label(self, text="")
        self.current_label.grid(row=5, column=0, sticky="w", pady=(14, 2))
        self.progress_bar = ttk.Progressbar(self, maximum=100, mode="determinate")
        self.progress_bar.grid(row=6, column=0, sticky="ew")
        self.progress_label = ttk.Label(self, text="")
        self.progress_label.grid(row=7, column=0, sticky="w", pady=(2, 0))
        self.device_label = ttk.Label(self, text="", foreground="gray40")
        self.device_label.grid(row=8, column=0, sticky="w", pady=(2, 0))

        ttk.Label(self, text="Transcrição:").grid(row=9, column=0, sticky="w", pady=(12, 2))
        # "Abas": um botão com ícone por arquivo transcrito. Clicar troca o texto da caixa.
        self.view_var = tk.StringVar()
        self.chips_frame = ttk.Frame(self)
        self.chips_frame.grid(row=10, column=0, sticky="ew")
        self.chips_frame.bind("<Configure>", self._layout_chips)
        self.chips_hint = ttk.Label(
            self.chips_frame, text="Clique para ver a transcrição de:", foreground="gray40"
        )

        editor = ttk.Frame(self)
        editor.grid(row=11, column=0, sticky="nsew")
        editor.columnconfigure(0, weight=1)
        editor.rowconfigure(0, weight=1)
        # undo=True dá Ctrl+Z/Ctrl+Y; wrap="word" quebra a linha entre palavras, não no meio delas
        self.text = tk.Text(
            editor, wrap="word", undo=True, height=10, font=("Segoe UI", 11), state="disabled"
        )
        self.text.grid(row=0, column=0, sticky="nsew")
        text_scroll = ttk.Scrollbar(editor, command=self.text.yview)
        text_scroll.grid(row=0, column=1, sticky="ns")
        self.text.configure(yscrollcommand=text_scroll.set)
        self.text.bind("<<Modified>>", self._on_modified)
        self.text.bind("<Button-3>", self._on_right_click)
        self.root.bind("<Control-s>", lambda _event: self.save_current())
        for number, color in enumerate(SPEAKER_COLORS):
            self.text.tag_configure(f"spk{number}", foreground=color)
        self.text.tag_configure("speaker_name", font=("Segoe UI", 11, "bold"))

        self.editor_note = ttk.Label(self, text=EDITOR_HINT, foreground="gray40", wraplength=760)
        self.editor_note.grid(row=12, column=0, sticky="w", pady=(4, 0))

        # Só aparece quando a transcrição na tela é de uma reunião.
        self.names_frame = ttk.LabelFrame(self, text="Nomes dos falantes", padding=6)
        self.names_frame.grid(row=13, column=0, sticky="ew", pady=(8, 0))
        self.names_frame.grid_remove()

        footer = ttk.Frame(self)
        footer.grid(row=14, column=0, sticky="w", pady=(10, 0))
        self.copy_button = ttk.Button(footer, text="Copiar tudo", command=self.copy_all)
        self.copy_button.grid(row=0, column=0, padx=(0, 8))
        self.save_button = ttk.Button(footer, text="Salvar alterações", command=self.save_current)
        self.save_button.grid(row=0, column=1, padx=(0, 8))
        self.open_button = ttk.Button(
            footer, text="Abrir pasta desta transcrição", command=self.open_folder
        )
        self.open_button.grid(row=0, column=2)
        self._refresh_buttons()

    # ---- ações do usuário ----

    def choose_files(self) -> None:
        chosen = filedialog.askopenfilenames(
            title="Escolha vídeos ou áudios", filetypes=file_dialog_types()
        )
        added = self.add_files([Path(name) for name in chosen])
        if len(added) == 1:
            subject = f"O arquivo foi adicionado à lista:\n{added[0].name}"
        elif added:
            subject = f"{len(added)} arquivos foram adicionados à lista."
        else:
            return  # nada escolhido (janela fechada) ou tudo já estava na lista
        messagebox.showinfo(
            "Arquivos adicionados",
            f"{subject}\n\nAgora clique no botão “Transcrever” para gerar o texto.",
        )

    def add_files(self, paths: list[Path]) -> list[Path]:
        """Põe na lista o que ainda não estava nela e devolve só o que entrou agora."""
        added = [path for path in dict.fromkeys(paths) if path not in self.files]
        self.files.extend(added)
        self._refresh_buttons()
        return added

    def add_link(self) -> None:
        """Baixa o áudio do link colado e põe o arquivo na lista, pronto para transcrever."""
        if self.is_running:
            return
        try:
            url = download.validate_url(self.url_entry.get())
        except ValueError as error:
            messagebox.showwarning("Link não aceito", str(error))
            return
        self.cancel_event.clear()
        self.worker = threading.Thread(target=self._run_download, args=(url,), daemon=True)
        self.worker.start()
        self._refresh_buttons()

    def clear_files(self) -> None:
        if self.dirty and not messagebox.askyesno(
            "Limpar lista",
            f"Há alterações não salvas em {len(self.dirty)} arquivo(s). "
            "Limpar a lista descarta essas alterações.\n\nLimpar mesmo assim?",
        ):
            return
        self.files.clear()
        self.buffers.clear()
        self.results.clear()
        self.dirty.clear()
        self.meetings.clear()
        self.speaker_names.clear()
        self.speaker_counts.clear()
        self._show(None)
        self._refresh_buttons()

    def start(self) -> None:
        pending = [path for path in self.files if path not in self.results]
        if not pending or self.is_running:
            return
        self.cancel_event.clear()
        self.saved = 0
        self.failed = 0
        self.meeting_cancelled = False
        self.progress_bar["value"] = 0
        self.progress_label.configure(text="")
        language = LANGUAGES[self.language.get()]
        speakers_count = self._participants() if self.meeting_enabled else None
        self.ran_meeting = speakers_count is not None
        self.worker = threading.Thread(
            target=self._run, args=(pending, language, speakers_count), daemon=True
        )
        self.worker.start()
        self._refresh_buttons()

    # ---- reunião: opções, nomes e correção de trechos ----

    @property
    def meeting_enabled(self) -> bool:
        return self.meeting_var.get()

    def _participants(self) -> int:
        """Número de participantes do campo, sempre dentro dos limites."""
        try:
            number = int(self.speakers_spin.get())
        except ValueError:
            number = MIN_PARTICIPANTS
        return min(max(number, MIN_PARTICIPANTS), MAX_PARTICIPANTS)

    def _on_meeting_toggle(self) -> None:
        """Ligou o modo reunião: mostra o aviso de consentimento (uma vez) antes de aceitar."""
        if self.meeting_enabled and not self.consent_given:
            if messagebox.askokcancel("Antes de usar em reunião", CONSENT_TEXT):
                self.consent_given = True
            else:
                self.meeting_var.set(False)
        self._refresh_buttons()

    def _speaker_total(self, path: Path) -> int:
        """Quantos falantes mostrar nos nomes e no menu: os informados ou os que apareceram."""
        turns = self.meetings[path].turns
        used = max((turn.speaker for turn in turns), default=0) + 1
        return max(self.speaker_counts.get(path, 1), used)

    def _turn_at(self, index: str) -> int | None:
        """Número do trecho (turno) que está na posição `index` da caixa, se houver."""
        for tag in self.text.tag_names(index):
            if tag.startswith("turn"):
                return int(tag[4:])
        return None

    def _on_right_click(self, event) -> None:
        path = self.displayed
        if path not in self.meetings:
            return
        turn = self._turn_at(f"@{event.x},{event.y}")
        if turn is None:
            return
        names = self.speaker_names.get(path, {})
        current = self.meetings[path].turns[turn].speaker
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label="Quem falou neste trecho?", state="disabled")
        for number in range(self._speaker_total(path)):
            mark = "✓ " if number == current else "    "
            menu.add_command(
                label=mark + speakers.speaker_name(names, number),
                command=lambda number=number: self.reassign_turn(path, turn, number),
            )
        menu.tk_popup(event.x_root, event.y_root)

    def reassign_turn(self, path: Path, turn: int, speaker: int) -> None:
        """Troca o falante de um trecho e regrava o .txt e o .srt."""
        turns = speakers.reassign_turn(self.meetings[path].turns, turn, speaker)
        self._save_meeting(path, turns, self.speaker_names.get(path, {}))

    def apply_names(self) -> None:
        """Usa os nomes digitados em todos os trechos e regrava o .txt e o .srt."""
        path = self.displayed
        if path not in self.meetings:
            return
        names = {
            number: entry.get().strip()
            for number, entry in self.name_entries.items()
            if entry.get().strip()
        }
        self._save_meeting(path, self.meetings[path].turns, names)

    def _save_meeting(self, path: Path, turns, names: dict[int, str]) -> None:
        result = self.meetings[path]
        try:
            saved = meeting.save_meeting(result, turns, names)
        except OSError as error:
            messagebox.showerror("Não foi possível salvar", f"{result.txt_path}\n\n{error}")
            return
        self.meetings[path] = self.results[path] = saved
        self.speaker_names[path] = names
        self._remember_meeting_text(path)
        if path == self.displayed:
            top = self.text.yview()[0]
            self._show(path)
            self.text.yview_moveto(top)
        self._flash(f"Salvo: {saved.txt_path.name} e {saved.srt_path.name} atualizados.")

    def _remember_meeting_text(self, path: Path) -> None:
        """Guarda o texto da reunião (para 'Copiar tudo') igual ao que está no .txt."""
        names = self.speaker_names.get(path, {})
        self.buffers[path] = speakers.render_txt(self.meetings[path].turns, names).rstrip("\n")

    def _insert_meeting(self, path: Path) -> None:
        """Escreve os trechos na caixa: nome do falante colorido e em negrito, depois a fala."""
        names = self.speaker_names.get(path, {})
        for number, turn in enumerate(self.meetings[path].turns):
            if number:
                self.text.insert("end", "\n\n")
            tags = (f"turn{number}", f"spk{turn.speaker % len(SPEAKER_COLORS)}", "speaker_name")
            self.text.insert("end", f"{speakers.speaker_name(names, turn.speaker)}: ", tags)
            self.text.insert("end", turn.text, (f"turn{number}",))

    def _refresh_names_panel(self) -> None:
        """Mostra (ou esconde) um campo de nome para cada falante da reunião na tela."""
        for child in self.names_frame.winfo_children():
            child.destroy()
        self.name_entries = {}
        path = self.displayed
        if path not in self.meetings:
            self.names_frame.grid_remove()
            return
        self.names_frame.grid()
        names = self.speaker_names.get(path, {})
        total = self._speaker_total(path)
        for number in range(total):
            row, column = divmod(number, NAMES_PER_ROW)
            cell = ttk.Frame(self.names_frame)
            cell.grid(row=row, column=column, padx=(0, 12), pady=2, sticky="w")
            ttk.Label(cell, text=f"Falante {number + 1}:").grid(row=0, column=0, padx=(0, 4))
            entry = ttk.Entry(cell, width=14)
            entry.insert(0, names.get(number, ""))
            entry.grid(row=0, column=1)
            entry.bind("<Return>", lambda _event: self.apply_names())
            self.name_entries[number] = entry
        ttk.Button(self.names_frame, text="Aplicar nomes", command=self.apply_names).grid(
            row=(total - 1) // NAMES_PER_ROW + 1, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

    def _hint(self) -> str:
        return MEETING_HINT if self.displayed in self.meetings else EDITOR_HINT

    def cancel(self) -> None:
        if self.is_running:
            self.cancel_event.set()
            self.current_label.configure(text="Cancelando… (termina o trecho atual)")

    def open_folder(self) -> None:
        """Abre a pasta da transcrição que está na tela, com o .txt dela já selecionado."""
        result = self.results.get(self.displayed) if self.displayed else None
        if result is None:
            return
        if result.txt_path.exists():
            # '/select,' vem separado do caminho para o Explorer aceitar nomes com espaços
            subprocess.Popen(["explorer", "/select,", str(result.txt_path)])
        elif hasattr(os, "startfile"):
            os.startfile(result.txt_path.parent)

    def copy_all(self) -> None:
        content = self.text.get("1.0", "end-1c")
        if not content:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self._flash("Texto copiado para a área de transferência.")

    def save_current(self) -> None:
        path = self.displayed
        if path is None or path not in self.dirty:
            return
        result = self.results[path]
        try:
            self.results[path] = engine.save_edits(result, self.buffers[path])
        except OSError as error:
            messagebox.showerror("Não foi possível salvar", f"{result.txt_path}\n\n{error}")
            return
        self.dirty.discard(path)
        self._flash(f"Salvo: {result.txt_path.name} e {result.srt_path.name} atualizados.")
        self._refresh_buttons()

    def on_close(self) -> None:
        if self.is_running:
            if not messagebox.askyesno(
                "Sair",
                "Há uma transcrição em andamento. Sair mesmo assim?\n"
                "O que já foi transcrito fica salvo.",
            ):
                return
            self.cancel_event.set()
        if self.dirty and not messagebox.askyesno(
            "Sair",
            f"Há alterações não salvas em {len(self.dirty)} arquivo(s).\n\nSair sem salvar?",
        ):
            return
        self.root.destroy()

    # ---- editor ----

    def _selected_path(self) -> Path | None:
        selection = self.listbox.curselection()
        return self.files[selection[0]] if selection else None

    def _on_select(self, _event=None) -> None:
        self._show(self._selected_path())
        self._refresh_buttons()

    def _on_chip(self, path: Path) -> None:
        self._show(path)
        self._refresh_buttons()

    def _show(self, path: Path | None) -> None:
        """Põe na caixa o texto de `path` (ou deixa vazia) e marca o arquivo na lista."""
        self.displayed = path
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if path in self.meetings:
            self._insert_meeting(path)
        elif path is not None:
            self.text.insert("1.0", self.buffers.get(path, ""))
        self.text.edit_reset()  # o Ctrl+Z não pode "desfazer" a troca de arquivo
        self.text.edit_modified(False)
        self._update_editor_state()
        self._refresh_names_panel()
        if self._flash_job is None:
            self.editor_note.configure(text=self._hint())
        self.listbox.selection_clear(0, "end")
        if path in self.files:
            index = self.files.index(path)
            self.listbox.selection_set(index)
            self.listbox.see(index)

    def _update_editor_state(self) -> None:
        # Reunião: o texto é só para ler; nomes e trechos mudam pelos controles próprios.
        editable = (
            self.displayed in self.results
            and self.displayed != self.transcribing
            and self.displayed not in self.meetings
        )
        self.text.configure(state="normal" if editable else "disabled")

    def _append_live(self, piece: str) -> None:
        """Acrescenta o pedaço que acabou de chegar da transcrição (a caixa é só leitura)."""
        self.text.configure(state="normal")
        self.text.insert("end", piece)
        self.text.see("end")
        self.text.edit_modified(False)
        self.text.configure(state="disabled")

    def _on_modified(self, _event=None) -> None:
        """Roda quando o texto muda. Só edição do usuário conta como 'alteração'."""
        if not self.text.edit_modified():
            return
        self.text.edit_modified(False)  # rearma o aviso para a próxima edição
        path = self.displayed
        if path is None or path == self.transcribing or path not in self.results:
            return
        self.buffers[path] = self.text.get("1.0", "end-1c")
        self.dirty.add(path)
        self._refresh_buttons()

    def _flash(self, message: str) -> None:
        """Mostra um aviso curto no lugar da dica e depois volta à dica."""
        if self._flash_job is not None:
            self.after_cancel(self._flash_job)
        self.editor_note.configure(text=message)
        self._flash_job = self.after(FLASH_MS, self._end_flash)

    def _end_flash(self) -> None:
        self._flash_job = None
        self.editor_note.configure(text=self._hint())

    # ---- lista de arquivos e abas ----

    def _label(self, path: Path) -> str:
        if path == self.transcribing:
            return f"… {path.name}"
        if path in self.results:
            suffix = "  (alterado)" if path in self.dirty else ""
            return f"✓ {path.name}{suffix}"
        return path.name

    def _refresh_list(self) -> None:
        labels = [self._label(path) for path in self.files]
        if labels == list(self.listbox.get(0, "end")):
            return  # nada mudou: não mexe na lista (evita piscar e perder a rolagem)
        selected = self.listbox.curselection()
        self.listbox.delete(0, "end")
        for label in labels:
            self.listbox.insert("end", label)
        if selected and selected[0] < len(labels):
            self.listbox.selection_set(selected[0])

    def _chip_text(self, path: Path) -> str:
        icon = ICON_AUDIO if is_audio(path) else ICON_VIDEO
        name = path.name
        if len(name) > CHIP_NAME_MAX:
            name = name[: CHIP_NAME_MAX - 1] + "…"
        status = "  …" if path == self.transcribing else ("  ●" if path in self.dirty else "")
        return f"{icon} {name}{status}"

    def _refresh_chips(self) -> None:
        paths = [p for p in self.files if p in self.results or p == self.transcribing]
        signature = [(str(path), self._chip_text(path)) for path in paths]
        if signature != self._chip_signature:
            for button in self.chip_buttons:
                button.destroy()
            self.chip_buttons = [
                ttk.Radiobutton(
                    self.chips_frame,
                    text=self._chip_text(path),
                    value=str(path),
                    variable=self.view_var,
                    style="Toolbutton",
                    command=lambda path=path: self._on_chip(path),
                )
                for path in paths
            ]
            for button in self.chip_buttons:
                button.bind("<Configure>", self._layout_chips)  # refaz o layout se o tamanho mudar
            self._chip_signature = signature
            self._chip_layout_key = ()
            self._layout_chips()
            self.after_idle(self._layout_chips)  # de novo quando as abas já tiverem tamanho final
        self.view_var.set(str(self.displayed) if self.displayed else "")

    def _layout_chips(self, _event=None) -> None:
        """Distribui as abas em linhas, quebrando para a linha de baixo quando falta espaço."""
        widgets = (self.chips_hint, *self.chip_buttons)
        width = self.chips_frame.winfo_width()
        # A chave inclui o tamanho pedido por cada aba: as abas só ganham o tamanho final
        # depois de aparecerem, e aí o layout precisa ser refeito com a medida certa.
        key = (width, tuple(widget.winfo_reqwidth() for widget in widgets))
        if key == self._chip_layout_key:
            return
        self._chip_layout_key = key
        for widget in widgets:
            widget.grid_forget()
        if not self.chip_buttons:
            return  # sem transcrições, a faixa some por inteiro
        limit = width if width > 1 else 10_000  # antes de a janela aparecer, tudo numa linha
        x = row = column = 0
        for widget in widgets:
            needed = widget.winfo_reqwidth() + 8
            if column and x + needed > limit:
                row, column, x = row + 1, 0, 0
            widget.grid(row=row, column=column, padx=(0, 4), pady=2, sticky="w")
            x += needed
            column += 1

    # ---- estado ----

    @property
    def is_running(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def _refresh_buttons(self) -> None:
        running = self.is_running
        idle = "disabled" if running else "normal"
        self.add_button.configure(state=idle)
        self.clear_button.configure(state=idle)
        self.url_entry.configure(state=idle)
        self.link_button.configure(state=idle)
        self.language.configure(state="disabled" if running else "readonly")
        self.meeting_check.configure(state="disabled" if running else "normal")
        counting = self.meeting_enabled and not running
        self.speakers_spin.configure(state="readonly" if counting else "disabled")
        has_pending = any(path not in self.results for path in self.files)
        self.start_button.configure(state="normal" if has_pending and not running else "disabled")
        self.cancel_button.configure(state="normal" if running else "disabled")
        has_text = self.displayed is not None and bool(self.buffers.get(self.displayed))
        self.copy_button.configure(state="normal" if has_text else "disabled")
        self.save_button.configure(state="normal" if self.displayed in self.dirty else "disabled")
        self.open_button.configure(state="normal" if self.displayed in self.results else "disabled")
        self._refresh_list()
        self._refresh_chips()

    # ---- thread de trabalho (nunca mexe na janela; só posta mensagens) ----

    def _post(self, kind: str, payload=None) -> None:
        self.messages.put((kind, payload))

    def _run(
        self, files: list[Path], language: str | None, participants: int | None = None
    ) -> None:
        """Transcreve a fila. Com `participants`, cada arquivo é tratado como reunião."""
        try:
            if self.loaded is None:
                self._post(
                    "status",
                    "Carregando o modelo… (na primeira vez baixa alguns GB e pode demorar)",
                )
                self.loaded = engine.load_model()
            self._post("device", self.loaded.description)
            diarizer = self._prepare_diarizer() if participants else None
            for number, path in enumerate(files, start=1):
                if self.cancel_event.is_set():
                    break
                self._post("file_start", (number, len(files), path))
                try:
                    if participants:
                        result = self.transcribe_meeting(
                            self.loaded.model,
                            path,
                            num_speakers=participants,
                            diarizer=diarizer,
                            language=language,
                            on_progress=lambda phase, fraction: self._post(
                                "meeting_progress", (phase, fraction)
                            ),
                            on_text=lambda text, path=path: self._post("text", (path, text)),
                            cancel=self.cancel_event,
                        )
                    else:
                        result = engine.transcribe_file(
                            self.loaded.model,
                            path,
                            language=language,
                            on_progress=lambda progress: self._post("progress", progress),
                            on_text=lambda text, path=path: self._post("text", (path, text)),
                            cancel=self.cancel_event,
                        )
                except Exception as error:  # um arquivo ruim não derruba o resto da fila
                    self._post("file_error", (path, str(error)))
                    continue
                if participants:
                    self._post("meeting_done", (path, participants, result))
                else:
                    self._post("file_done", (path, result))
            self._post("finished")
        except download.DownloadCancelled:
            self._post("finished")  # cancelou enquanto baixava os modelos de voz
        except Exception as error:
            self._post("fatal", str(error))

    def _prepare_diarizer(self):
        """Baixa (se faltar) e confere os modelos de voz; devolve o identificador de falantes."""
        self._post("status", "Preparando os modelos de voz… (na primeira vez baixa uns 35 MB)")
        paths = self.ensure_models(
            models.default_models_dir(),
            on_progress=lambda spec, progress: self._post("model_progress", (spec, progress)),
            cancel=self.cancel_event,
        )
        return self.make_diarizer(paths["segmentation"], paths["embedding"])

    def _run_download(self, url: str) -> None:
        self._post("dl_start")
        try:
            audio = self.download_audio(
                url,
                self.download_folder,
                on_progress=lambda progress: self._post("dl_progress", progress),
                cancel=self.cancel_event,
            )
        except download.DownloadCancelled:
            self._post("dl_cancelled")
        except Exception as error:  # DownloadError já traz a mensagem pronta
            self._post("dl_error", str(error))
        else:
            self._post("dl_done", audio)
        self._post("dl_end")

    # ---- mensagens da thread -> janela ----

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                self._handle(kind, payload)
        except queue.Empty:
            pass
        self._poll_job = self.root.after(POLL_MS, self._poll)

    def _handle(self, kind: str, payload) -> None:
        if kind == "status":
            self.current_label.configure(text=payload)
        elif kind == "device":
            self.device_label.configure(text=f"Rodando em: {payload}")
        elif kind == "file_start":
            number, total, path = payload
            self.current_label.configure(text=f"Arquivo {number} de {total}: {path.name}")
            self.progress_bar["value"] = 0
            self.progress_label.configure(text="Preparando o áudio…")
            self.transcribing = path
            self.buffers[path] = ""
            self.dirty.discard(path)
            self._show(path)  # o texto vai aparecendo na caixa enquanto é transcrito
        elif kind == "text":
            path, piece = payload
            self.buffers[path] = self.buffers.get(path, "") + piece
            if path == self.displayed:
                self._append_live(piece)
        elif kind == "progress":
            progress: Progress = payload
            self.progress_bar["value"] = progress.fraction * 100
            self.progress_label.configure(text=describe(progress))
        elif kind == "model_progress":
            spec, progress = payload
            self.current_label.configure(text=f"Baixando o modelo de {spec.name}…")
            self.progress_bar["value"] = progress.fraction * 100
            self.progress_label.configure(text=download.describe_download(progress))
        elif kind == "meeting_progress":
            phase, fraction = payload
            step = (
                "Etapa 1 de 2: transcrevendo a fala"
                if phase == meeting.PHASE_TRANSCRIBING
                else "Etapa 2 de 2: identificando quem fala (leva alguns minutos)"
            )
            self.progress_bar["value"] = fraction * 100
            self.progress_label.configure(text=f"{step} • {fraction * 100:.0f}%")
        elif kind == "meeting_done":
            path, count, result = payload
            self.transcribing = None
            if result.cancelled:  # cancelado: a reunião não grava nada, então continua pendente
                self.meeting_cancelled = True
                self.buffers.pop(path, None)
            else:
                self.saved += 1
                self.results[path] = self.meetings[path] = result
                self.speaker_names[path] = {}
                self.speaker_counts[path] = count
                self._remember_meeting_text(path)
            if path == self.displayed:
                self._show(path)  # troca o texto corrido pelo texto com os falantes
            self._update_editor_state()
        elif kind == "file_done":
            path, result = payload
            if not result.cancelled:
                self.saved += 1
            self.results[path] = result
            self.transcribing = None
            self._update_editor_state()
        elif kind == "file_error":
            path, message = payload
            self.failed += 1
            self.transcribing = None
            self.buffers.pop(path, None)
            if path == self.displayed:
                self._show(path)
            messagebox.showerror("Não foi possível transcrever", f"{path.name}\n\n{message}")
        elif kind == "fatal":
            self.transcribing = None
            self._update_editor_state()
            messagebox.showerror("Erro", payload)
            self.current_label.configure(text="Erro. Veja a mensagem e tente de novo.")
        elif kind == "finished":
            self._finish()
        elif kind.startswith("dl_"):
            self._handle_download(kind, payload)
        self._refresh_buttons()

    def _handle_download(self, kind: str, payload) -> None:
        if kind == "dl_start":
            self.current_label.configure(text="Baixando o áudio do link…")
            self.progress_bar["value"] = 0
            self.progress_label.configure(text="Conectando…")
        elif kind == "dl_progress":
            self.progress_bar["value"] = payload.fraction * 100
            self.progress_label.configure(text=download.describe_download(payload))
        elif kind == "dl_done":
            self.progress_bar["value"] = 100
            self.url_entry.configure(state="normal")
            self.url_entry.delete(0, "end")
            self.add_files([payload.path])
            self._show(payload.path)
            self.current_label.configure(
                text=f"Áudio baixado: {payload.title}. Clique em Transcrever."
            )
            self.progress_label.configure(text=f"Salvo em: {payload.path.parent}")
            # Aviso em janela: o download pode demorar e o usuário estar olhando outra coisa.
            messagebox.showinfo(
                "Download concluído",
                f"O áudio foi baixado:\n{payload.title}\n\n"
                "Agora clique no botão “Transcrever” para gerar o texto.",
            )
        elif kind == "dl_cancelled":
            self.progress_label.configure(text="")
            self.current_label.configure(text="Download cancelado.")
        elif kind == "dl_error":
            self.progress_label.configure(text="")
            self.current_label.configure(text="Não foi possível baixar o áudio. Veja a mensagem.")
            messagebox.showerror("Não foi possível baixar", payload)
        elif kind == "dl_end":
            # o fim da thread só é visto como "parada" depois desta mensagem
            self._finish_job = self.after(50, self._refresh_buttons)

    def _finish(self) -> None:
        cancelled = self.cancel_event.is_set()
        if cancelled and self.meeting_cancelled:
            text = "Cancelado. A reunião cancelada não grava arquivos; é só transcrever de novo."
        elif cancelled:
            text = "Cancelado. O que já foi transcrito ficou salvo ao lado do arquivo original."
        else:
            text = f"Pronto: {self.saved} arquivo(s) transcrito(s)."
            if self.failed:
                text += f" {self.failed} com erro."
            text += " Revise o texto abaixo; os .txt e .srt estão ao lado dos originais."
        self.current_label.configure(text=text)
        # o fim da thread só é visto como "parada" depois desta mensagem
        self._finish_job = self.after(50, self._refresh_buttons)
        # Aviso em janela: uma aula longa leva minutos e o usuário pode estar em outra janela.
        if cancelled:
            detail = (
                "Uma reunião cancelada não grava arquivos; é só transcrever de novo."
                if self.meeting_cancelled
                else "O que já foi transcrito ficou salvo ao lado do arquivo original."
            )
            messagebox.showinfo(
                "Transcrição cancelada", f"A transcrição foi cancelada.\n\n{detail}"
            )
        elif self.saved:  # se tudo falhou, as mensagens de erro já avisaram
            extra = f"\n{self.failed} arquivo(s) com erro." if self.failed else ""
            if self.ran_meeting:
                review = (
                    "Troque “Falante 1”, “Falante 2”… pelos nomes na área abaixo do texto e, "
                    "se um trecho estiver com a pessoa errada, clique nele com o botão direito. "
                )
            else:
                review = "Revise o texto na tela: dá para editar, copiar e salvar. "
            messagebox.showinfo(
                "Transcrição concluída",
                f"Pronto! {self.saved} arquivo(s) transcrito(s).{extra}\n\n{review}"
                "Os arquivos .txt e .srt já estão salvos ao lado do original "
                "(botão “Abrir pasta desta transcrição”).",
            )


def _enable_sharp_text() -> None:
    """Evita texto borrado em telas com escala acima de 100% (só no Windows)."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def main() -> None:
    _enable_sharp_text()
    set_app_identity()
    root = tk.Tk()
    set_window_icon(root)
    root.title("Transcrever Vídeo")
    root.geometry("860x800")
    root.minsize(700, 700)
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()
