# Stella Rossa: come funziona e come si sviluppa

## Cosa fa
1. Avvisa sulle uscite USA del calendario ufficiale: previsione prima del dato (T-30 minuti), dato appena pubblicato.
2. Registra ogni segnale nel registro previsioni e lo valuta a +30 e +60 minuti sui prezzi.
3. Apre sul conto **DEMO** IG un ordine per ogni segnale con livelli, una sola volta per evento e asset.
4. Produce il riepilogo mensile a fine mese (`stella-mensile.yml`).

## Orari
- Cron GitHub `7 11-21 * * 1-5` (UTC): è la riserva.
- Sveglia Cloudflare (repo Gagarin, `cloudflare/sveglia-bot`): ogni 10 minuti nei feriali tra le 11 e le 20 UTC. Avvia `oracle.yml` anche quando il cron di GitHub ritarda.
- Una run resta in vita fino a 75 minuti solo se un controllo è previsto entro 45 minuti; altrimenti esce subito. È normale vedere molte run di zero minuti.
- Un solo job alla volta (`concurrency: stella-rossa-calendar-main`). Una run in coda viene sostituita dalla più recente: le annullate sono normali.

## Stato
- Registro, deduplicazione Telegram e ordini stanno in `data/oracle.sqlite3`, salvato come cache Actions `stella-calendar-v1-*`.
- Ogni run ripristina l'ultima cache e la salva a fine run (anche in caso di errore).
- Limite noto: se una run si interrompe prima del salvataggio, lo stato torna a quello della run precedente. Per questo gli ordini sono idempotenti (vedi invarianti).

## Fonti dei prezzi
- **Registro previsioni**: Capital.com (1 minuto, punto medio bid/ask) per oro, WTI e Brent, se copre tutta la finestra. Altrimenti Yahoo. Ogni valutazione registra la fonte (`fonte` per asset). Il riepilogo `python -m oracle.journal` conta le fonti (`fonti_prezzi`).
- **Ordini IG**: prezzo IG del momento, sul conto demo.
- Dal 16 dicembre 2026 il registro misura su Capital. Prima di quella data le valutazioni sono su Yahoo (`non_registrata` nel riepilogo). Un confronto tra periodi va fatto solo a parità di fonte.

## Invarianti (non si violano senza decisione esplicita)
1. Nessun ripiego silenzioso: ogni passaggio di fonte finisce nel log con `[PRICE]`.
2. Un evento apre al massimo un ordine per asset (`ig:segnali_eseguiti`), anche se lo stato viene ricaricato.
3. Il conto è sempre demo: il client rifiuta `IG_ENV` diverso da `demo`.
4. Il trading resta spento se manca un secret IG (`IG_TRADING`).
5. Regole di segnale, livelli, dimensione e chiusura non cambiano senza approvazione del titolare.

## Come si sviluppa
- Lavoro sul branch `claude/commodities-analysis-bot-chat-cywpjt`. Nessun merge su `main` senza un "Fallo" esplicito per quel merge.
- Ogni modifica passa dai test con il comando della CI: `python -m unittest discover -s tests -v`. Un test in stile pytest non viene eseguito dalla CI.
- Una modifica alla volta. Dopo ogni merge si controlla la prima run reale: il log deve mostrare `[PRICE]` solo quando c'è un ripiego, e il riepilogo deve contare le fonti.
- Niente nuove fonti, nuovi strumenti o nuovi orari senza decisione esplicita.

## Controllo dopo un merge
- `oracle.yml`: ultima run `success`, nessun `Traceback`.
- `python -m oracle.journal`: `fonti_prezzi` presente e coerente con quanto atteso.
- Telegram: un solo messaggio per evento e per fase.
