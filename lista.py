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
    nadpis, tlacitko = "Tip od nás", "Prohlédnout"
    oddily = []  # [(nazev, [url, ...])]
    vlastni_nazvy = {}  # zakladni_url -> název z banky
    for radek in open(cesta, encoding="utf-8"):
        r = radek.strip()
        if not r or r.startswith("#"):
            continue
        if r.lower().startswith("nadpis:"):
            nadpis = r.split(":", 1)[1].strip() or nadpis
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
                oddily.append(("Tip", []))
            oddily[-1][1].append(url)
    return nadpis, tlacitko, oddily, vlastni_nazvy


def zakladni_url(url):
    """https://www.prodiscgolf.cz/star-fox/137034?x=1 -> prodiscgolf.cz/star-fox"""
    u = url.strip().split("#")[0].split("?")[0].rstrip("/").lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    u = re.sub(r"/\d+$", "", u)  # číslo varianty na konci
    return u


# ---------- feed ----------

def stahni_feed(cesta=None):
    if cesta:
        return open(cesta, "rb").read()
    req = urllib.request.Request(FEED_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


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
        zvoleny = None
        for u in urls:
            varianty = produkty.get(zakladni_url(u))
            if not varianty:
                continue
            skladem = [v for v in varianty if v["skladem"]]
            if not skladem:
                continue
            # když minule šla konkrétní varianta a je pořád skladem, nech ji (fotka se zbytečně nemění)
            minula = (predchozi.get("vyber", {}).get(nazev) or {}).get("varianta_id")
            v = next((x for x in skladem if x["id"] == minula), skladem[0])
            zvoleny = {"banka_url": u, "varianta_id": v["id"], **v}
            break
        if zvoleny is None and urls:
            varovani.append(f"V oddílu „{nazev}“ není skladem žádný disk, lišta ho vynechá.")
        vysledek.append((nazev, zvoleny))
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
    return rozdel_nazev(d["nazev"])[0]


def lista_html(nadpis, tlacitko, vybrane, vlastni_nazvy):
    """Jedna tabulka, každý údaj ve vlastním řádku. Řádek má výšku podle nejdelšího obsahu,
    takže cena a tlačítko jsou u obou disků vždy ve stejné výšce, ať má název kolik chce řádků."""
    e = html.escape
    plne = [(n, d) for n, d in vybrane if d]
    if not plne:
        return ""
    pocet = len(plne)
    sirka = f"{100 // pocet}%"

    def pad(i, nahore, dole):
        vlevo = "35px" if i == 0 else "10px"
        vpravo = "35px" if i == pocet - 1 else "10px"
        return f"padding:{nahore} {vpravo} {dole} {vlevo};text-align:center;"

    def radek(fn, valign="top"):
        return "<tr>" + "".join(
            f'<td width="{sirka}" valign="{valign}" style="{fn(i, n, d)}</td>' for i, (n, d) in enumerate(plne)
        ) + "</tr>"

    stitky = radek(lambda i, n, d: pad(i, "10px", "8px") + '">'
                   f'<span style="font-size:11px;font-weight:bold;letter-spacing:1px;text-transform:uppercase;color:#14B35B;">{e(n)}</span>')
    fotky = radek(lambda i, n, d: pad(i, "0", "0") + '">'
                  f'<a href="{e(d["url"])}" style="text-decoration:none;"><img src="{e(d["foto"])}" alt="{e(zobrazovany_nazev(d, vlastni_nazvy))}" width="200" '
                  'style="display:block;width:100%;max-width:200px;height:auto;margin:0 auto;border:0;"></a>', valign="middle")
    nazvy = radek(lambda i, n, d: pad(i, "12px", "4px") + 'font-size:14px;font-weight:bold;color:#000000;line-height:1.4;">'
                  f'{e(zobrazovany_nazev(d, vlastni_nazvy))}')
    ceny = radek(lambda i, n, d: pad(i, "0", "12px") + 'font-size:14px;font-weight:bold;color:#004B41;">'
                 f'{e(cena_text(d["cena"]))}', valign="bottom")
    tlacitka = radek(lambda i, n, d: pad(i, "0", "25px") + '">'
                     f'<a href="{e(d["url"])}" style="display:inline-block;background-color:#14B35B;color:#FFFFFF;font-weight:bold;'
                     f'font-size:14px;text-decoration:none;padding:8px 18px;">{e(tlacitko)}</a>')
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="background-color:#FFFFFF;font-family:Montserrat, Helvetica, Arial, sans-serif;">'
        f'<tr><td colspan="{pocet}" style="padding:20px 35px 10px 35px;font-size:17px;font-weight:bold;color:#004B41;">'
        f"{e(nadpis)}</td></tr>{stitky}{fotky}{nazvy}{ceny}{tlacitka}</table>"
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
    args = ap.parse_args()

    nadpis, tlacitko, oddily, vlastni_nazvy = nacti_banku(BANKA)
    predchozi = json.load(open(STAV, encoding="utf-8")) if os.path.exists(STAV) else {}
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
            nahrada = f"nahrazen diskem {d['nazev']} ({d['banka_url']})" if d else "náhrada skladem není, oddíl se v liště nezobrazí"
            zmeny.append(f"- **{nazev}:** došel {minule.get('nazev', m_url)}, {nahrada}.")

    for nazev, d in vybrane:
        print(f"{nazev}: {d['nazev'] + ' | ' + d['url'] if d else 'NIC SKLADEM'}")
    for v in varovani:
        print("VAROVÁNÍ:", v)

    open(VYSTUP, "w", encoding="utf-8").write(feed_xml(lista_html(nadpis, tlacitko, vybrane, vlastni_nazvy)))

    nove_varovani = sorted(set(varovani) - set(predchozi.get("varovani", [])))
    if zmeny or nove_varovani:
        telo = ""
        if zmeny:
            telo += "Disk z lišty došel a skript ho vyměnil:\n\n" + "\n".join(zmeny) + "\n\n"
        if nove_varovani:
            telo += "Je potřeba se podívat do banky:\n\n" + "\n".join(f"- {v}" for v in nove_varovani) + "\n\n"
        telo += "Banku upravíš v souboru banka.txt."
        zalozit_issue("Lišta Tip od nás: " + ("došel disk" if zmeny else "kontrola banky"), telo)

    json.dump(
        {
            "vyber": {n: ({k: d[k] for k in ("banka_url", "varianta_id", "nazev", "url")} if d else None) for n, d in vybrane},
            "varovani": sorted(set(varovani)),
        },
        open(STAV, "w", encoding="utf-8"),
        ensure_ascii=False,
        indent=2,
    )


if __name__ == "__main__":
    sys.exit(main())
