# Sortilegio

## Convertire un PDF scansionato in Markdown

[`scripts/pdf_to_markdown.py`](./scripts/pdf_to_markdown.py) trasforma la
scansione di un librogame in un file Markdown con riferimenti incrociati
(«vai al 42» → `[42](#42)`) e illustrazioni ritagliate, raddrizzate e, per le
doppie pagine, ricucite. Richiede Python 3.10+, [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki)
con i dati `ita` e le dipendenze in `scripts/requirements.txt`.

```sh
pip install -r scripts/requirements.txt
python scripts/pdf_to_markdown.py "references/libro.pdf"   # ~4 minuti per 260 pagine
```

L'output va in `references/md/<nome>/`:
il file `.md`, la cartella `images/` e `report.md`, che elenca avvisi,
paragrafi mancanti e ogni operazione di ritaglio/allineamento applicata alle
immagini, con fogli di contatto per il controllo visivo. I dadi a fondo
pagina vengono conservati come immagini. Opzioni utili: `--pages 28-45`,
`--skip-ornaments`, `--reuse-ocr` (riusa l'OCR e le immagini già calcolati,
senza richiedere Tesseract) e `--debug`.
Le didascalie delle illustrazioni, presenti dal volume 2, vengono trascritte
in corsivo sotto l'immagine. Per aggiungerle a una conversione precedente,
riesegui lo script senza `--reuse-ocr`. Se il titolo nell'avventura è
`1. (fig. 1)`, solo il numero diventa un'intestazione (`### 1`); il
riferimento alla figura resta nel testo sottostante. I rimandi a paragrafi
mancanti sono segnalati nel report invece di diventare link rotti. Le correzioni
al riconoscimento dei titoli si applicano anche rigenerando il Markdown con
`--reuse-ocr`.

## Creare il progetto mdBook unico

[`scripts/markdown_to_mdbook.py`](./scripts/markdown_to_mdbook.py) raccoglie
tutti i volumi Markdown sotto `references/md/` in un unico progetto navigabile,
escludendo i `report.md` di verifica. Ogni volume ha tre sezioni: **Regole**
(`regole.md`), **Avventura** (`avventura.md`) e **Libro della magia** (`magia.md`).
Il generatore confronta il testo delle sezioni di regole e del Libro della magia
nei volumi, tollerando gli errori OCR (cifre al posto di lettere, accenti, tabelle
lasciate come figura). Quelle presenti in tutti i volumi vengono inserite una sola
volta nella sezione iniziale **Introduzione** (`regolamento/introduzione.md`), che
nel menu ha come sottosezioni **Regolamento** (`regolamento/regole.md`) e
**Libro della magia** (`regolamento/magia.md`), usando la versione con meno errori OCR; i link
dell'indice di ogni volume puntano lì. Nei volumi restano solo le parti diverse:
**Introduzione** (introduzione, Libra con l'esempio del volume, mappa e foglio
avventura), **Avventura** e, se avanzano contenuti non comuni dopo gli
incantesimi (pubblicità di fine volume), una pagina **Appendice**. Con un solo
volume o senza sezioni in comune non viene creato nessun Regolamento.
La prima illustrazione con didascalia viene spostata in **Avventura** insieme
alla didascalia; se non ci sono didascalie, viene spostata la prima illustrazione.
La pagina iniziale **Sortilegio** e il menu laterale mostrano l'Introduzione comune e,
sotto il titolo di ciascun volume, le sue sezioni, senza il prefisso `Sortilegio - `. Il titolo
apre la copertina e l'indice (`inizio.md`); **Introduzione** apre direttamente
la sezione delle regole del volume. Ogni pagina delle regole del volume ha anche un link
**Inizia l'avventura**. Ciascun volume mantiene link e immagini nella propria
cartella; le immagini del Regolamento stanno in `regolamento/images/<volume>/`. Dai Markdown precedenti il generatore recupera i numeri
rimasti in citazioni o didascalie OCR e collega i riferimenti nel testo e nelle
tabelle di incantesimi solo ai paragrafi presenti. I confini mancanti o ambigui
e i riferimenti non risolti vengono segnalati. Le immagini dei dadi a fondo
pagina sono centrate nella colonna di lettura. Il pannello Dadi mostra due dadi
casuali all'apertura; un clic sui dadi li rilancia.

Da PowerShell, con [mdBook](https://rust-lang.github.io/mdBook/guide/installation.html)
disponibile nel `PATH` (la CI usa la versione 0.4.52):

```powershell
python scripts\markdown_to_mdbook.py references\md
mdbook serve mdbook --open
```

Il libro usa solo il tema chiaro, anche se il sistema preferisce il tema scuro.
Il selettore non viene mostrato.

Per generare l'HTML statico in `mdbook/book/` usa `mdbook build mdbook`.
Se `mdbook/` esiste già, usa `--out "$env:TEMP\sortilegio-mdbook"` e poi
`mdbook serve "$env:TEMP\sortilegio-mdbook" --open` per provare il nuovo output
senza sovrascriverlo. La destinazione deve essere nuova ed esterna ai sorgenti.
Passando un singolo file invece della cartella, l'output predefinito rimane
`<nome>-mdbook` accanto al file.

## Pubblicare con GitHub Pages

Non pubblicare i volumi senza i diritti necessari, comprese le illustrazioni.
Una volta verificati i diritti per tutti i file sotto `references/md/`:

1. In **Settings → Pages → Build and deployment**, scegli **GitHub Actions**.
2. In **Settings → Secrets and variables → Actions → Variables**, imposta
   la variabile di repository `PUBLISH_BOOKS` a `true`.
3. In **Actions**, avvia **Pubblica mdBook** su `main`. Le modifiche successive
   ai volumi o al generatore su `main` aggiornano il sito automaticamente.

Il [workflow](./.github/workflows/pages.yml) carica solo l'HTML e le risorse
generate da mdBook, non i PDF originali né i report OCR. Non serve commettere
la cartella `mdbook/`. I file già tracciati sotto `references/` restano visibili
secondo le impostazioni del repository, indipendentemente da GitHub Pages.