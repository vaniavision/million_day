#!/usr/bin/env python3
"""Scarica l'archivio MillionDay da milliondaylotto.it e aggiorna estrazioni.json.

Uso:
  python aggiorna.py            # aggiorna l'anno in corso (e il precedente a gennaio)
  python aggiorna.py --tutto    # scarica tutti gli anni dal 2018 a oggi
  python aggiorna.py --file pagina.html --anno 2026   # prova il parser su una pagina salvata
"""
import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE = "https://milliondaylotto.it/archivio/{anno}"
PRIMO_ANNO = 2018
FILE_DATI = Path(__file__).with_name("estrazioni.json")
MAX_NUM = 55
HEADERS = {"User-Agent": "Mozilla/5.0 (archivio personale MillionDay; aggiornamento poche volte al giorno)"}

RE_DATA_LINK = re.compile(r"(\d{2})-(\d{2})-(\d{4})")
RE_ORA = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
RE_CONCORSO = re.compile(r"(?:concorso|conc\.?|estrazione\s*n\.?|n\.|nr\.?|n°|#)\s*(\d{1,4})", re.I)
RE_EXTRA = re.compile(r"extra\s*million\s*day\s*:?", re.I)
RE_INTERO = re.compile(r"\b\d{1,4}\b")
MESI = {m: i + 1 for i, m in enumerate(
    "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre".split())}
RE_DATA_TESTO = re.compile(r"\b(\d{1,2})\s+(" + "|".join(MESI) + r")\s+(\d{4})\b", re.I)


class ErroreParser(Exception):
    pass


def _scomponi(testo):
    """Toglie concorsi e orari dal testo e restituisce (concorsi, orari, numeri) in ordine."""
    testo = RE_DATA_TESTO.sub(" ", testo)
    testo = re.sub(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", " ", testo)
    concorsi = [int(m.group(1)) for m in RE_CONCORSO.finditer(testo)]
    testo = RE_CONCORSO.sub(" ", testo)
    orari = [f"{int(h):02d}:{m}" for h, m in RE_ORA.findall(testo)]
    testo = RE_ORA.sub(" ", testo)
    numeri = [int(x) for x in RE_INTERO.findall(testo)]
    return concorsi, orari, numeri


def _a_cinquine(numeri, n_estrazioni, concorsi):
    """Divide i numeri in cinquine. Se ogni gruppo ha un numero in più, il primo è il concorso."""
    if n_estrazioni and len(numeri) == 5 * n_estrazioni:
        return [numeri[i * 5:(i + 1) * 5] for i in range(n_estrazioni)], concorsi
    if n_estrazioni and len(numeri) == 6 * n_estrazioni and not concorsi:
        gruppi = [numeri[i * 6:(i + 1) * 6] for i in range(n_estrazioni)]
        return [g[1:] for g in gruppi], [g[0] for g in gruppi]
    if not n_estrazioni and numeri and len(numeri) % 5 == 0:
        return [numeri[i:i + 5] for i in range(0, len(numeri), 5)], concorsi
    raise ErroreParser(f"trovati {len(numeri)} numeri per {n_estrazioni} estrazioni")


def analizza_riga(data_iso, testo):
    testo = " ".join(testo.split())
    parti = RE_EXTRA.split(testo, maxsplit=1)
    principale = parti[0]
    extra = parti[1] if len(parti) > 1 else ""

    conc, orari, numeri = _scomponi(principale)
    n = len(orari) or (len(numeri) // 5 if len(numeri) in (5, 10) else 0)
    cinquine, conc = _a_cinquine(numeri, n, conc)
    n = len(cinquine)
    if not orari:
        orari = [""] * n

    extra_cinquine = [None] * n
    if extra.strip():
        conc_x, _, numeri_x = _scomponi(extra)
        ex, conc_x = _a_cinquine(numeri_x, n, conc_x)
        # abbina per concorso se possibile, altrimenti per ordine
        if conc and conc_x and len(conc_x) == n and set(conc_x) == set(conc[:n]):
            mappa = dict(zip(conc_x, ex))
            extra_cinquine = [mappa[c] for c in conc[:n]]
        else:
            extra_cinquine = ex

    risultato = []
    for i in range(n):
        voce = {"d": data_iso, "t": orari[i], "c": conc[i] if i < len(conc) else None,
                "n": sorted(cinquine[i])}
        if extra_cinquine[i] is not None:
            voce["x"] = sorted(extra_cinquine[i])
        controlla(voce)
        risultato.append(voce)
    return risultato


def controlla(v):
    for chiave in ("n", "x"):
        if chiave not in v:
            continue
        nums = v[chiave]
        if len(nums) != 5 or len(set(nums)) != 5 or not all(1 <= x <= MAX_NUM for x in nums):
            raise ErroreParser(f"cinquina non valida {chiave}={nums} il {v['d']} {v['t']}")
    if "x" in v and set(v["x"]) & set(v["n"]):
        raise ErroreParser(f"numeri Extra uguali ai principali il {v['d']} {v['t']}")


def _data_riga(tr):
    for a in tr.find_all("a", href=True):
        m = RE_DATA_LINK.search(a["href"])
        if m and "estraz" in a["href"]:
            g, me, an = m.groups()
            return f"{an}-{me}-{g}"
    m = RE_DATA_TESTO.search(tr.get_text(" "))
    if m:
        g, mese, an = m.groups()
        return f"{an}-{MESI[mese.lower()]:02d}-{int(g):02d}"
    return None


def analizza_pagina(html, anno):
    zuppa = BeautifulSoup(html, "html.parser")
    estrazioni, errori = [], []
    for tr in zuppa.find_all("tr"):
        celle = tr.find_all(["td", "th"])
        if len(celle) < 2:
            continue
        data_iso = _data_riga(tr)
        if not data_iso or not data_iso.startswith(str(anno)):
            continue
        testo = " ".join(c.get_text(" ") for c in celle[1:])
        try:
            estrazioni.extend(analizza_riga(data_iso, testo))
        except ErroreParser as e:
            errori.append(f"{data_iso}: {e} | testo: {testo[:200]}")
    return estrazioni, errori


def scarica(anno, sessione):
    for tentativo in range(3):
        try:
            r = sessione.get(BASE.format(anno=anno), headers=HEADERS, timeout=30)
            r.raise_for_status()
            return r.text
        except requests.RequestException as e:
            print(f"  tentativo {tentativo + 1} fallito: {e}")
            time.sleep(10 * (tentativo + 1))
    return None


def chiave(v):
    return (v["d"], v["t"])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tutto", action="store_true")
    p.add_argument("--file")
    p.add_argument("--anno", type=int)
    a = p.parse_args()

    if a.file:
        est, err = analizza_pagina(Path(a.file).read_text(encoding="utf-8"), a.anno)
        print(json.dumps(est[:4], ensure_ascii=False, indent=1))
        print(f"{len(est)} estrazioni, {len(err)} errori")
        for e in err[:10]:
            print(" !", e)
        return

    esistenti = {}
    if FILE_DATI.exists():
        for v in json.loads(FILE_DATI.read_text(encoding="utf-8"))["estrazioni"]:
            esistenti[chiave(v)] = v

    oggi = dt.date.today()
    if a.tutto or not esistenti:
        anni = range(PRIMO_ANNO, oggi.year + 1)
    else:
        anni = [oggi.year] + ([oggi.year - 1] if oggi.month == 1 else [])

    sessione = requests.Session()
    nuove = 0
    for anno in anni:
        print(f"Anno {anno}...")
        html = scarica(anno, sessione)
        if html is None:
            if a.tutto or not esistenti:
                raise SystemExit(f"Impossibile scaricare l'anno {anno}")
            # sito momentaneamente irraggiungibile: riprova al prossimo giro, senza segnalare errori
            print(f"::warning::Sito non raggiungibile per l'anno {anno}, riprovo al prossimo aggiornamento")
            continue
        est, errori = analizza_pagina(html, anno)
        print(f"  {len(est)} estrazioni lette, {len(errori)} righe non lette")
        for e in errori[:5]:
            print("  !", e)
        if errori and len(errori) > max(3, len(est) // 50):
            raise SystemExit(f"Troppe righe non lette per il {anno}: il sito potrebbe aver cambiato formato.")
        if not est:
            raise SystemExit(f"Nessuna estrazione trovata per il {anno}: il sito potrebbe aver cambiato formato.")
        for v in est:
            if esistenti.get(chiave(v)) != v:
                nuove += 1
            esistenti[chiave(v)] = v
        time.sleep(3)

    if nuove == 0 and FILE_DATI.exists():
        print("Nessuna novità.")
        return
    tutte = sorted(esistenti.values(), key=lambda v: (v["d"], v["t"]))
    FILE_DATI.write_text(json.dumps({
        "aggiornato": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "fonte": "milliondaylotto.it",
        "estrazioni": tutte,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Totale {len(tutte)} estrazioni, {nuove} nuove.")


if __name__ == "__main__":
    main()
