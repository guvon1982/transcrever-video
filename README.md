# transcrever-video

Aplicativo simples para Windows que transcreve **vídeos e áudios** (aulas, palestras, reuniões) em texto, de graça e **local**: o arquivo não sai do seu computador (a internet só é usada se você colar um link).

> **Status: funciona, em fase de testes.** O app já transcreve, mostra e edita o texto e gera `.txt` e `.srt`. Ainda não há versão numerada (release); o código mais recente fica na branch `develop`.

## Como usar

1. Instale o [Python 3.12 ou mais novo](https://www.python.org/downloads/) (marque "Add python.exe to PATH").
2. Baixe este repositório (botão **Code → Download ZIP**) e extraia.
3. Dê dois cliques em `instalar.bat` (só na primeira vez; baixa as dependências).
4. Dê dois cliques em `iniciar.bat` para abrir o app.

## O que o app faz

- Transcrever vídeo (`mp4`, `mkv`, `avi`, `mov`, `webm`…) e áudio (`mp3`, `wav`, `m4a`, `flac`, `ogg`…).
- Aceitar também o **link de um vídeo do YouTube**: o app baixa só o áudio (bem menor que o vídeo), guarda em `Documentos\Transcrever Vídeo` e põe na fila. Links de lista de reprodução, transmissão ao vivo e vídeos privados ou que exigem login não funcionam; outros sites (como o Vimeo, que exige login) ainda não são aceitos. Baixe o vídeo por conta própria e use "Adicionar arquivos".
- Mostrar **barra de progresso** e **estimativa de tempo restante**.
- Mostrar a **transcrição na própria janela**, aparecendo enquanto é feita, e deixar você **editar, apagar trechos e copiar** o texto.
- Gerar `.txt` (texto corrido) e `.srt` (legenda com horários) ao lado do arquivo original.
- Organizar o texto em **parágrafos** (pela pontuação, pelas pausas e pelo tamanho), em vez de uma linha por trecho.
- Ao salvar uma edição, atualizar o `.txt` **e** o `.srt`. A legenda acompanha o texto palavra por palavra: palavras editadas mantêm o horário, trechos apagados somem da legenda, e dividir ou juntar parágrafos não mexe nela.
- Mostrar uma "aba" com ícone (▶ vídeo, ♪ áudio) para cada arquivo transcrito, para alternar entre as transcrições com um clique.
- Funcionar com placa de vídeo NVIDIA de 4 GB, ou só com o processador (mais lento).
- **Reuniões (Meet, Teams…):** marque "Reunião com várias pessoas" e diga quantos participantes havia. O texto sai com **quem falou o quê** (“Falante 1: …”), você troca os rótulos pelos nomes e corrige qualquer trecho com o botão direito. Funciona em um arquivo de reunião que você já tenha gravado (o app ainda não grava reuniões). A identificação roda no processador, offline, depois da transcrição: uma reunião de 1 hora leva cerca de 15 minutos a mais. Erra mais em falas muito curtas e quando duas pessoas falam ao mesmo tempo. Pode exigir o consentimento dos participantes (LGPD).

## Como funciona

Usa o [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (licença MIT), uma implementação rápida do modelo Whisper da OpenAI. Na primeira execução o modelo é baixado do Hugging Face (alguns GB, uma vez só). Depois disso, nada é enviado para a internet.

Para baixar de links usa o [yt-dlp](https://github.com/yt-dlp/yt-dlp) (domínio público). O YouTube muda com frequência e o yt-dlp precisa acompanhar: se um link que funcionava parar de funcionar, atualize com:

```powershell
.venv\Scripts\python -m pip install -U yt-dlp
```

Baixar vídeos pode ferir os termos de uso de alguns sites. Use só para conteúdo que você tem direito de assistir e para uso pessoal.

## Privacidade

- A transcrição é local: nada do que você transcreve sai do computador.
- A internet só é usada para baixar o modelo (uma vez), para baixar os modelos de voz do modo reunião (uns 35 MB, uma vez, do GitHub, conferidos por checksum) e, se você colar um link, para baixar o áudio dele.
- Este repositório **nunca** deve conter vídeos, áudios, transcrições ou modelos: o `.gitignore` bloqueia esses arquivos.

## Segurança

Encontrou uma falha? Veja o [SECURITY.md](SECURITY.md) para reportar de forma privada.

## Licença

[MIT](LICENSE).
