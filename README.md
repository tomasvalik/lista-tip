# Lišta „Tip od nás“ do e-mailů proDiscgolf.cz

Dva disky na konci e-mailů v Ecomailu. Jeden pro každého, jeden pro zkušenější.

## Jak vyměnit disk

1. Otevři soubor `banka.txt` a klikni na tužku (Edit).
2. Přesuň odkaz disku, který chceš v mailech, na začátek jeho oddílu. Nový disk přidáš tak, že vložíš odkaz na jeho stránku na e-shopu.
3. Dole klikni na „Commit changes“.

Za pár minut se lišta přegeneruje a Ecomail si ji stáhne. Průběh uvidíš v záložce **Actions**.

## Co se děje samo

Každé ráno v 7:00 (v letním čase v 8:00) skript zkontroluje v heureka feedu e-shopu, jestli jsou oba disky skladem. Když první disk dojde, vezme další skladem ze stejného oddílu a založí upozornění v záložce **Issues**. GitHub ti ho pošle mailem.

Upozornění přijde taky, když odkaz v bance nejde najít na e-shopu (překlep, smazaný produkt).

## Soubory

- `banka.txt`: banka disků, jediný soubor, který se upravuje ručně
- `lista.xml`: hotová lišta pro Ecomail, generuje se sama
- `stav.json`: co je zrovna v liště, generuje se samo
- `lista.py` a `.github/workflows/lista.yml`: skript a jeho spouštění
