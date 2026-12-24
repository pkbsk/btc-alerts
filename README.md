# btc-alerts

Monitor alertów BTC uruchamiany przez GitHub Actions w ciągłej pętli: przebieg sprawdza rynek co ~60 s przez ok. 5 h 40 min i sam uruchamia następny.
Powiadomienia przychodzą na telefon przez aplikację [ntfy](https://ntfy.sh); temat jest w sekrecie `NTFY_TOPIC`.

- `alerts.json` – lista alertów (zarządza nią Claude; typy opisane w polu `_help`).
- `monitor.py` – skrypt sprawdzający (dane: Hyperliquid, zapasowo Gemini).
- Stan (które alerty już zadziałały, historia OI) jest w cache Actions, nie w repo.
- Alert bez `repeat: true` działa raz. Żeby uzbroić go ponownie, zmień jego `id`.

Test powiadomienia: Actions → BTC alerts monitor → Run workflow → zaznacz „test”.
