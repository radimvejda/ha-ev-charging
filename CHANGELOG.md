# Changelog

Nejnovější verze je nahoře. Každá změna se zapisuje rovnou do části připravované verze. Popis vydání na GitHubu se skládá z tohoto souboru: beta obsahuje změny od posledního vydání, plná verze všechny změny od poslední plné verze.

Část `### Od poslední plné verze` je krátký souhrn pro plné vydání. Zobrazí se nahoře a změny podle verzí se pod ním sbalí. Beta ji vynechá.

Verze zatím prošly jen simulovanými testy, ne provozem na skutečných zařízeních.

## 0.6.0 (29. 12. 2026)

Po aktualizaci otevři u vozu i nabíječky **Upravit** a potvrď chybové stavy, do té doby se chyby nesledují. Ostatní nastavení, ID entit i historie zůstávají.

### Nové

- Host se povoluje v hlavním nastavení integrace. Po zapnutí vznikne zařízení **Host** s počtem nabíjení, energií, dobou, posledním nabíjením a nabíječkou, na které právě je. Údaje pocházejí z nabíječek, součty se doplní i z dosavadní historie.
- Vůz má vlastní ovládání: **Spustit nabíjení**, **Zastavit nabíjení** a **Výběr nabíječky**. Výběr ukazuje nabíječku, ke které je vůz právě přiřazený.
- Nabíjení jde spustit i vozem. Když nabíječku nejde z Home Assistantu spustit, použije se tlačítko startu vozu. Když není jasné, u které nabíječky vůz je, a některá z nich může už dodávat proud, spustí se vůz a nabíječka se najde podle začátku nabíjení.
- Chyba nabíječky podle vybraných stavů. Po 10 sekundách ukončí nabíjení a do odeznění brání novému nabíjení i přiřazení vozu. Stav nabíječky má novou hodnotu „Chyba“.
- Chyba vozu, která brání nabíjení. Chová se jako chyba nabíječky, ale platí jen pro daný vůz. Obecné chyby vozu integrace nesleduje.
- Notifikace o chybě, začátku a konci nabíjení a o potřebě zastavit ho ručně. Zapínají se v nastavení integrace, příjemců může být víc a údaje o nabíjení jsou volitelné.
- Notifikace v mobilní aplikaci a v panelu Oznámení mají stálé ID. Nahrazují se a zmizí, když přestanou platit.

### Změněno

- Údaje o probíhajícím nabíjení mají vlastní zařízení **Nabíjení** u každé nabíječky: začátek, doba, SOC, cíl, energie, účinnost, užitečný výkon a předpokládaný konec. ID entit i historie zůstávají. Automatizace, které míří na celé zařízení nabíječky, uprav.
- Volba hosta u nabíječky je výjimka pro jednu nabíječku. Zobrazí se, jen když je host povolený v hlavním nastavení. Dosavadní nastavení nabíječek platí dál.
- Pole **Odpojený** je nepovinné. Když zůstane prázdné, odpojený je každý stav, který není připojený, nabíjení, dokončeno ani chyba.
- Význam stavů ukazuje entitu jen jednou nad skupinou.
- Omezovač při nabíjení nepřekročí požadovaný proud a po skončení ho do nabíječky vrátí.
- Když kabel i nabíjení hlásí jedna entita, stavy nabíjení se vybírají jen v části Nabíjení. Připojený kabel si integrace odvodí sama.

### Opraveno

- **Požadovaný proud** se do nabíječky zapíše hned, i když se nenabíjí. Dřív se zapsal až při nabíjení.
- **Požadovaný proud** ukazuje proud nastavený v nabíječce, dřív ukazoval její maximum. Změna v aplikaci nabíječky se převezme. Když omezovač proud sníží, skutečnou hodnotu ukazuje atribut `charger_current`.

## 0.4.3 (29. 12. 2026)

### Nové

- Význam stavů má pro kabel a pro nabíjení samostatnou část. Pod každým výběrem stavů je název entity, které se týká, její aktuální stav a ID.

### Změněno

- Nastavení ukazuje jen pole, která mají při dané volbě smysl. Omezovač podle režimu: bez omezení žádná další pole, pevný limit jen příkon, podle entity entitu, rezervu a nepovinný strop.
- U nabíječky se tlačítka start a stop skryjí, když je vybraný spínač, a pevný proud, když je vybrané řízení proudu.
- Hodnoty skrytých polí se při uložení odstraní.
- Stejný stav už nemůže být ve dvou polích, například u připojeného i odpojeného kabelu. Když ho přidáš do druhého pole, z původního se při uložení odebere.

## 0.4.2 (29. 12. 2026)

### Nové

- Integrace má vlastní ikonu, zobrazí se v Home Assistantu, v Marketplace i v README.
- Na výkon a energii stačí jedna hodnota: okamžitý výkon, celkové kWh, nebo kWh za relaci. Ostatní se dopočítá, u nabíječky i u vozu. Nastavení a README to uvádějí.
- Výkon vypočítaný z čítače se použije i pro odhad konce. Atribut `source` u entity výkonu říká, zda je hodnota měřená (`power`), nebo vypočítaná (`counter`).

### Opraveno

- Zastavení pozastaveného nabíjení se mohlo zapsat do historie a součtů dvakrát.

## 0.4.1 (29. 12. 2026)

### Repozitář

- Verze se vydávají workflow **Prepare release**: beta z větve `dev`, plná verze z `main`. Před zveřejněním proběhnou všechny kontroly.
- Každá změna se kontroluje automaticky: formát, testy a pravidla Home Assistantu a HACS.
- Číslo verze integrace je u bety i plné verze stejné, liší se jen značka vydání.

## 0.4.0 (28. 12. 2026)

### Změněno

- Detekce kabelu a detekce nabíjení jsou oddělené, u vozu i nabíječky. Entita pro kabel určuje jen kabel, entita pro nabíjení jen nabíjení. Připojení a nabíjení se vyhodnotí z kombinace obou.
- Pokud nabíječka hlásí obojí jednou entitou, vybere se v obou polích.
- Stav, který není označený jako nabíjení, znamená, že nabíjení neprobíhá.
- Při automatickém přiřazení zbývající dvojice se ověřuje, zda si údaje o nabíjení vozu a nabíječky neodporují.

### Repozitář

- Release notes se přejmenovaly na `CHANGELOG.md`.
- Pro novou verzi se automaticky připraví koncept vydání se značkou, názvem a popisem z tohoto souboru.

**Po aktualizaci:** nastavení se převede samo. U nabíječky otevři **Upravit** a na druhé stránce zkontroluj, že u kabelu jsou i stavy, při kterých se nabíjí.

## 0.3.5 (28. 12. 2026)

První veřejná testovací verze.

### Nové

- Veřejný repozitář pod licencí GPL-3.0-or-later, instalace přes Marketplace.

### Změněno

- README používá obecné příklady entit.

Nabíjení a párování se proti 0.3.3 nezměnily.

## 0.3.4 (28. 12. 2026)

### Nové

- Soubor `hacs.json` pro instalaci přes Marketplace.

### Opraveno

- Odkaz na dokumentaci v integraci vede na její repozitář místo obecné stránky Home Assistantu.

## 0.3.3 (28. 12. 2026)

### Změněno

- Kontrola polohy používá přesně vybranou zónu. Přídavek 500 m a přičítání nepřesnosti GPS se zrušily.

**Po aktualizaci:** pokud u vozu používáš polohu, ověř, že zóna pokrývá i to, kam vůz v garáži ukazuje.

## 0.3.2 (28. 12. 2026)

### Nové

- Tlačítko **Nabíjet hosta** u každé nabíječky, která má hosta povoleného a jde spustit.
- Akce `start_charging` má volbu `guest`.
- U nabíječky lze zvolit zónu pro kontrolu polohy vozu, výchozí je domov.

### Změněno

- Poloha se posuzuje vůči zóně nabíječky a počítá s nepřesností GPS. Bez vyplněné polohy se nic nekontroluje.
- Při zakázaném hostu se volba Host nenabízí a akce ji odmítne.

### Opraveno

- U nabíječky bez informace o připojení zůstávalo označení hosta i pro další nabíjení.

**Po aktualizaci:** nic není nutné měnit. Pokud máš u vozu vyplněnou polohu a nepotřebuješ ji, můžeš ji odebrat.

## 0.3.1 (28. 12. 2026)

### Nové

- Nejdelší odezva se nastavuje u vozu i nabíječky (10 až 1800 s, výchozí 180 s).

### Změněno

- Když je host povolený, zbývající dvojice se nepřiřazuje automaticky.
- Nerozpoznané nabíjení se při povoleném hostu zapíše do historie jako host.

## 0.3.0 (28. 12. 2026)

### Nové

- Vozy a nabíječky jsou samostatná zařízení s vlastními entitami, přidávají se a upravují v UI.
- Chybějící entity vypnou jen funkce, které je potřebují.
- Poskytnutý a užitečný výkon a energie, účinnost, odhad konce.
- Historie a statistiky podle vozu i nabíječky, akce `get_history`.
- Volitelný omezovač celkového příkonu, pevný nebo podle entity.
- Přepínač **Nabíjení povoleno** a číslo **Požadovaný proud** pro řízení zvenku.

### Opraveno

- Všechny kritické chyby z prověrky 0.2.0, například zapnutí nabíječky po stopu, ztracený cíl SOC a nabíjení druhého vozu pod prvním.

### Nekompatibilní změny

- Akce používají `charger` a `car` místo `charger_id` a `car_id`.
- `pair` a `unpair` nahrazuje `assign_car`, `set_target_soc` nahrazuje `set_target`, `start_from_vehicle` se zrušila.
- Senzory `ev_pairs`, `ev_sessions` a `ev_statistics` se odstraní.
- Zámek vozu a indikátor klimatizace se už nepoužívají.

**Po aktualizaci z 0.2.0:** nastavení a historie se převedou. U každé nabíječky otevři **Upravit** a doplň stavy s významem „bez vozu“.

## 0.2.0

Původní prototyp.
