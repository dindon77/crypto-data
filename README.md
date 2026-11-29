# crypto-data

Registratore automatico di dati di mercato **BTC** ed **ETH** (perpetual su Hyperliquid), pensato come base dati per il futuro esperimento con gli agenti AI di trading.

Gira da solo su GitHub Actions ogni 15 minuti. Non usa nessuna AI, quindi nessun credito Claude.

## Cosa registra

| Cartella | Contenuto | Frequenza |
|---|---|---|
| `data/candles_1m/<COIN>/<giorno>.csv` | Candele 1 minuto (o, h, l, c, volume, n. trade) | continue, senza buchi |
| `data/candles_15m/`, `data/candles_1h/` | Storico iniziale (~52 giorni a 15m, ~7 mesi a 1h) | una volta |
| `data/ctx/<COIN>/<giorno>.csv` | Mark, oracle, funding, **open interest**, premium, volume 24h | ogni 15 min |
| `data/book/<COIN>/<giorno>.csv` | Order book riassunto: spread, profondità a 0,1% e 0,5%, squilibrio bid/ask | ogni 15 min |
| `data/book_raw/<COIN>/<giorno>.jsonl` | Order book completo (20 livelli per lato) | ogni 15 min |
| `data/funding/<COIN>.csv` | Funding orario, storico dal 2023 | ogni ora |
| `data/status.json` | Ultima esecuzione ed eventuali errori | ogni giro |

Orari in UTC (ora italiana = UTC+1, UTC+2 d'estate).

Le candele si possono ricostruire anche in futuro da altre fonti. **Open interest, funding live e order book invece non tornano indietro**: per questo vanno registrati adesso.
