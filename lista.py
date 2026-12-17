#!/usr/bin/env python3
"""Generuje lištu "Tip od nás" pro Ecomail z banky disků a heureka feedu proDiscgolf.cz.

Spouští ho GitHub Action (viz .github/workflows/lista.yml). Lokálně jde pustit taky:
    python3 lista.py --feed cesta/k/heureka.xml
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET

FEED_URL = "https://www.prodiscgolf.cz/xml/heureka_1.xml"
BANKA = "banka.txt"
VYSTUP = "lista.xml"
STAV = "stav.json"
ZEME = ["CZ", "SK"]  # klíč datového feedu v Ecomailu = pole Země kontaktu
UA = "Mozilla/5.0 (compatible; proDiscgolf-lista/1.0)"


# ---------- banka ----------

def nacti_banku(cesta):
    nadpis, tlacitko, podnadpis = "Tipy od nás", "Prohlédnout", ""
    oddily = []  # [(nazev, [url, ...])]
    vlastni_nazvy = {}  # zakladni_url -> název z banky
    for radek in open(cesta, encoding="utf-8"):
        r = radek.strip()
        if not r or r.startswith("#"):
            continue
        if r.lower().startswith("nadpis:"):
            nadpis = r.split(":", 1)[1].strip() or nadpis
        elif r.lower().startswith("podnadpis:"):
            podnadpis = r.split(":", 1)[1].strip()
        elif r.lower().startswith("tlačítko:") or r.lower().startswith("tlacitko:"):
            tlacitko = r.split(":", 1)[1].strip() or tlacitko
        elif r.startswith("[") and r.endswith("]"):
            oddily.append((r[1:-1].strip(), []))
        elif r.startswith("http"):
            url, _, vlastni = r.partition("|")
            url = url.strip()
            if vlastni.strip():
                vlastni_nazvy[zakladni_url(url)] = vlastni.strip()
            if not oddily:
                oddily.append(("", []))  # odkazy bez oddílu = jeden společný výběr
            oddily[-1][1].append(url)
    return nadpis, podnadpis, tlacitko, oddily, vlastni_nazvy


def rotuj_banku(cesta, predchozi):
    """V každém oddílu přesune disk, který byl naposledy v liště, na konec oddílu.
    Komentáře a ostatní řádky zůstanou, jak jsou. Vrací True, když se něco změnilo."""
    radky = open(cesta, encoding="utf-8").read().split("\n")
    vyber = predchozi.get("vyber", {})
    zmena = False
    oddil, bloky = None, {}  # oddíl -> indexy řádků s odkazy
    for i, r in enumerate(radky):
        t = r.strip()
        if t.startswith("[") and t.endswith("]"):
            oddil = t[1:-1].strip()
            bloky.setdefault(oddil, [])
        elif t.startswith("http") and oddil is not None:
            bloky[oddil].append(i)
    for oddil, idx in bloky.items():
        if len(idx) < 2:
            continue
        aktivni = (vyber.get(oddil) or {}).get("banka_url")
        kde = next((i for i in idx if aktivni and zakladni_url(radky[i].split("|")[0]) == zakladni_url(aktivni)), idx[0])
        hodnoty = [radky[i] for i in idx]
        presun = radky[kde]
        hodnoty.remove(presun)
        hodnoty.append(presun)
        for i, h in zip(idx, hodnoty):
            if radky[i] != h:
                radky[i] = h
                zmena = True
    if zmena:
        open(cesta, "w", encoding="utf-8").write("\n".join(radky))
    return zmena


def rotace_zapnuta(cesta):
    for r in open(cesta, encoding="utf-8"):
        if r.strip().lower().startswith("rotace:"):
            return r.split(":", 1)[1].strip().lower() not in ("ne", "vypnuto", "off", "0")
    return True


def zakladni_url(url):
    """https://www.prodiscgolf.cz/star-fox/137034?x=1 -> prodiscgolf.cz/star-fox"""
    u = url.strip().split("#")[0].split("?")[0].rstrip("/").lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    u = re.sub(r"/\d+$", "", u)  # číslo varianty na konci
    return u


# ---------- feed ----------

def stahni_feed(cesta=None, pokusy=4):
    """Stáhne feed e-shopu. Když web neodpoví, zkusí to znovu (po 1, 2 a 4 minutách)."""
    if cesta:
        return open(cesta, "rb").read()
    import time
    for pokus in range(1, pokusy + 1):
        try:
            req = urllib.request.Request(FEED_URL, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            if b"SHOPITEM" not in data:
                raise ValueError(f"feed neobsahuje produkty ({len(data)} B)")
            return data
        except Exception as chyba:
            print(f"Feed se nepodařilo stáhnout (pokus {pokus}/{pokusy}): {chyba}", flush=True)
            if pokus == pokusy:
                raise SystemExit(
                    "Feed e-shopu neodpověděl ani na opakovaný pokus. Lišta v Ecomailu zůstává "
                    "z minulého běhu, nic se nerozbilo. Zkus později Run workflow."
                )
            time.sleep(60 * 2 ** (pokus - 1))


def text(el, *tagy):
    for t in tagy:
        x = el.find(t)
        if x is not None and x.text and x.text.strip():
            return x.text.strip()
    return ""


def je_skladem(item):
    """Heureka: DELIVERY_DATE 0 = skladem. Když feed posílá STOCK/AMOUNT, má přednost."""
    amount = item.find("STOCK/AMOUNT")
    if amount is not None and amount.text and amount.text.strip():
        try:
            return float(amount.text.strip().replace(",", ".")) > 0
        except ValueError:
            pass
    dd = text(item, "DELIVERY_DATE")
    return dd == "0"


def nacti_feed(data):
    """Vrátí {zakladni_url: [varianta, ...]} v pořadí feedu."""
    root = ET.fromstring(data)
    produkty = {}
    for item in root.iter():
        if item.tag.split("}")[-1] != "SHOPITEM":
            continue
        # odstraní namespace, kdyby ho feed měl
        for el in item.iter():
            el.tag = el.tag.split("}")[-1]
        url = text(item, "URL")
        if not url:
            continue
        cena = text(item, "PRICE_VAT")
        produkty.setdefault(zakladni_url(url), []).append({
            "id": text(item, "ITEM_ID"),
            "nazev": text(item, "PRODUCTNAME", "PRODUCT"),
            "url": url,
            "foto": text(item, "IMGURL"),
            "cena": cena,
            "vyrobce": text(item, "MANUFACTURER"),
            "skladem": je_skladem(item),
        })
    return produkty


# ---------- výběr ----------

def vyber(oddily, produkty, predchozi):
    """Pro každý oddíl vezme první disk z banky, který má variantu skladem."""
    vysledek, varovani = [], []
    for _, urls in oddily:
        for u in urls:
            if zakladni_url(u) not in produkty:
                varovani.append(f"Odkaz v bance nenalezen ve feedu e-shopu: {u}")
    for nazev, urls in oddily:
        # Oddíl se jménem = jeden disk se štítkem. Odkazy bez oddílu = dva disky bez štítku.
        pocet = 1 if nazev else 2
        klice = [nazev] if nazev else [f"#{k + 1}" for k in range(pocet)]
        zvolene = []
        for u in urls:
            if len(zvolene) == pocet:
                break
            if any(zakladni_url(z["banka_url"]) == zakladni_url(u) for z in zvolene):
                continue
            varianty = produkty.get(zakladni_url(u))
            if not varianty:
                continue
            skladem = [v for v in varianty if v["skladem"]]
            if not skladem:
                continue
            # když minule šla konkrétní varianta a je pořád skladem, nech ji (fotka se zbytečně nemění)
            minule = [(predchozi.get("vyber", {}).get(k) or {}).get("varianta_id") for k in klice]
            v = next((x for x in skladem if x["id"] in minule), skladem[0])
            zvolene.append({"banka_url": u, "varianta_id": v["id"], **v})
        if len(zvolene) < pocet and urls:
            kde = f"oddílu „{nazev}“" if nazev else "bance"
            varovani.append(f"V {kde} není skladem dost disků, lišta jich ukáže méně.")
        for i, k in enumerate(klice):
            vysledek.append((k, zvolene[i] if i < len(zvolene) else None))
    return vysledek, varovani


# ---------- HTML ----------

def rozdel_nazev(nazev):
    """'Innova Star Fox 180g Červená' -> ('Innova Star Fox', '180g Červená')"""
    m = re.search(r"\s(\d{3}(?:\s*-\s*\d{3})?\s*g\b.*)$", nazev)
    if m:
        return nazev[: m.start()].strip(), m.group(1).strip()
    return nazev, ""


def cena_text(cena):
    try:
        c = float(cena.replace(",", "."))
        return f"{c:,.0f}".replace(",", " ") + " Kč"
    except ValueError:
        return cena


def zobrazovany_nazev(d, vlastni_nazvy):
    if zakladni_url(d["banka_url"]) in vlastni_nazvy:
        return vlastni_nazvy[zakladni_url(d["banka_url"])]
    nazev = rozdel_nazev(d["nazev"])[0]
    vyrobce = d.get("vyrobce", "")
    if vyrobce and nazev.lower().startswith(vyrobce.lower() + " "):
        nazev = nazev[len(vyrobce) + 1:]
    return nazev


def lista_html(nadpis, podnadpis, vybrane, vlastni_nazvy):
    """Varianta B: tenká linka, nadpis a dvě nízké karty vedle sebe (fotka vlevo, štítek, název a cena vpravo).
    Na mobilu se karty samy přeskládají pod sebe (bez media queries). Outlook dostane pevnou tabulku."""
    e = html.escape
    F = "font-family:Montserrat, Helvetica, Arial, sans-serif;"
    plne = [(n, d) for n, d in vybrane if d]
    if not plne:
        return ""
    karty = []
    for n, d in plne:
        nazev = zobrazovany_nazev(d, vlastni_nazvy)
        url = e(d["url"])
        karty.append(
            '<div style="display:inline-block;vertical-align:middle;width:100%;max-width:265px;padding:6px 0;">'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td width="80" valign="middle" style="width:80px;"><a href="{url}" style="text-decoration:none;">'
            f'<img src="{e(d["foto"])}" alt="{e(nazev)}" width="80" style="display:block;width:80px;height:auto;border:0;"></a></td>'
            '<td valign="middle" style="padding:0 10px 0 12px;text-align:left;">'
            + (f'<p style="margin:0 0 4px 0;{F}font-size:10px;font-weight:bold;letter-spacing:1.2px;text-transform:uppercase;color:#14B35B;">{e(n)}</p>' if not n.startswith("#") else "")
            +
            f'<p style="margin:0;{F}font-size:14px;font-weight:bold;line-height:1.3;"><a href="{url}" style="color:#1A1A1A;text-decoration:none;">{e(nazev)}</a></p>'
            f'<p style="margin:2px 0 0 0;{F}font-size:14px;font-weight:normal;color:#444444;">{e(cena_text(d["cena"]))}</p>'
            "</td></tr></table></div>"
        )
    mso_mezi = '<!--[if mso]></td><td width="265" valign="middle"><![endif]-->'
    podnadpis_html = (
        f'<p style="margin:4px 0 0 0;{F}font-size:13px;font-weight:normal;color:#555555;">{e(podnadpis)}</p>' if podnadpis else ""
    )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#FFFFFF;">'
        '<tr><td style="padding:10px 35px 20px 35px;">'
        '<div style="border-top:1px solid #E6E6E6;padding-top:18px;margin-bottom:6px;">'
        f'<p style="margin:0;{F}font-size:15px;font-weight:bold;color:#004B41;">{e(nadpis)}</p>{podnadpis_html}</div>'
        '<div style="font-size:0;">'
        '<!--[if mso]><table role="presentation" width="530" cellpadding="0" cellspacing="0" border="0"><tr><td width="265" valign="middle"><![endif]-->'
        + mso_mezi.join(karty)
        + "<!--[if mso]></td></tr></table><![endif]-->"
        "</div></td></tr></table>"
    )


def feed_xml(obsah):
    obsah = obsah.replace("]]>", "]]]]><![CDATA[>")
    polozky = "".join(
        f"  <item>\n    <country>{z}</country>\n    <lista><![CDATA[{obsah}]]></lista>\n  </item>\n" for z in ZEME
    )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<data>\n{polozky}</data>\n'


# ---------- upozornění ----------

def zalozit_issue(nadpis, telo):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("UPOZORNĚNÍ (bez GitHubu):", nadpis, "\n", telo)
        return
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues",
        data=json.dumps({"title": nadpis, "body": telo}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=30)


# ---------- hlavní běh ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--feed", help="lokální heureka XML místo stahování")
    ap.add_argument("--banka", default=BANKA, help="soubor s bankou disků")
    ap.add_argument("--vystup", default=VYSTUP, help="kam uložit lištu pro Ecomail")
    ap.add_argument("--stav", default=STAV, help="soubor se stavem posledního výběru")
    ap.add_argument("--rotace", action="store_true", help="posunout pořadí disků v bance (úterní běh)")
    args = ap.parse_args()

    predchozi = json.load(open(args.stav, encoding="utf-8")) if os.path.exists(args.stav) else {}
    if args.rotace and rotace_zapnuta(args.banka):
        print("Rotace:", "pořadí posunuto" if rotuj_banku(args.banka, predchozi) else "nic k posunutí")
    nadpis, podnadpis, tlacitko, oddily, vlastni_nazvy = nacti_banku(args.banka)
    produkty = nacti_feed(stahni_feed(args.feed))
    print(f"Feed: {len(produkty)} produktů")

    vybrane, varovani = vyber(oddily, produkty, predchozi)

    # Došel disk, který byl minule v mailu a v bance pořád je? -> upozornit.
    zmeny = []
    for nazev, d in vybrane:
        minule = (predchozi.get("vyber", {}).get(nazev) or {})
        m_url = minule.get("banka_url")
        if not m_url or (d and d["banka_url"] == m_url):
            continue
        varianty = produkty.get(zakladni_url(m_url), [])
        v_bance = any(zakladni_url(u) == zakladni_url(m_url) for _, urls in oddily for u in urls)
        if v_bance and not any(v["skladem"] for v in varianty):
            if nazev.startswith("#"):
                ted = ", ".join(x["nazev"] for k, x in vybrane if k.startswith("#") and x) or "nic"
                zmeny.append(f"- Došel {minule.get('nazev', m_url)}. V liště je teď: {ted}.")
            else:
                nahrada = f"nahrazen diskem {d['nazev']} ({d['banka_url']})" if d else "náhrada skladem není, oddíl se v liště nezobrazí"
                zmeny.append(f"- **{nazev}:** došel {minule.get('nazev', m_url)}, {nahrada}.")

    for nazev, d in vybrane:
        print(f"{nazev}: {d['nazev'] + ' | ' + d['url'] if d else 'NIC SKLADEM'}")
    for v in varovani:
        print("VAROVÁNÍ:", v)

    open(args.vystup, "w", encoding="utf-8").write(feed_xml(lista_html(nadpis, podnadpis, vybrane, vlastni_nazvy)))

    nove_varovani = sorted(set(varovani) - set(predchozi.get("varovani", [])))
    if zmeny or nove_varovani:
        telo = ""
        if zmeny:
            telo += "Disk z lišty došel a skript ho vyměnil:\n\n" + "\n".join(zmeny) + "\n\n"
        if nove_varovani:
            telo += "Je potřeba se podívat do banky:\n\n" + "\n".join(f"- {v}" for v in nove_varovani) + "\n\n"
        telo += f"Banku upravíš v souboru {args.banka}."
        zalozit_issue(f"Lišta ({args.banka}): " + ("došel disk" if zmeny else "kontrola banky"), telo)

    json.dump(
        {
            "vyber": {n: ({k: d[k] for k in ("banka_url", "varianta_id", "nazev", "url")} if d else None) for n, d in vybrane},
            "varovani": sorted(set(varovani)),
        },
        open(args.stav, "w", encoding="utf-8"),
        ensure_ascii=False,
        indent=2,
    )


if __name__ == "__main__":
    sys.exit(main())
