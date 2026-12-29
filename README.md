<img src="custom_components/ev_charging/brand/icon.png" width="96" height="96" alt="Ikona integrace">

# EV Charging Session Manager

Integrace pro Home Assistant, která propojí vůz s nabíječkou, spustí a zastaví nabíjení, sleduje jeho průběh a ukládá historii. S vozy ani nabíječkami nekomunikuje přímo. Pracuje jen s entitami, které jí přiřadíš v UI, takže nezáleží na značce.

Ověřeno automatickými testy v Home Assistantu 2026.12.3 se simulovanými vozy a nabíječkami. **Na skutečných zařízeních zatím neběžela**, první nabíjení proto sleduj.

## Instalace

Před první instalací i před aktualizací zálohuj Home Assistant.

### Marketplace

Marketplace je součástí Home Assistantu od verze 2026.11 a nahrazuje HACS.

1. Otevři **Nastavení → Marketplace → Přidat z odkazu** a vlož `https://github.com/radimvejda/ha-ev-charging`.
2. Nainstaluj integraci a restartuj Home Assistant.

Testovací verze (prerelease) se nabízejí jen po zapnutí entity **Pre-release** u tohoto repozitáře. Entita je ve výchozím stavu zakázaná, nejdřív ji povol.

### Ručně

1. Zkopíruj složku `custom_components/ev_charging` do `/config/custom_components/`. Při aktualizaci starou složku nejdřív smaž.
2. Restartuj Home Assistant.

Použij jen jeden z obou způsobů.

### První nastavení

1. Pokud integraci ještě nemáš, přidej ji v **Nastavení → Zařízení a služby → Přidat integraci → EV Charging Session Manager**.
2. Na stránce integrace zvol **Přidat vůz** a **Přidat nabíječku**.

Nastavení i historie z 0.1 a 0.2 se převedou. U každé převedené nabíječky potom otevři **Upravit** a doplň stavy s významem „Odpojený“ v části **Kabel**, starší verze je neznala.

## Přiřazení entit

Povinný je u vozu jen název. U nabíječky je potřeba aspoň jeden údaj z těchto: spínač, detekce nabíjení, výkon nebo proud.

### Vůz

| Pole | K čemu je | Příklad |
|---|---|---|
| Stav baterie (SOC) | cíl nabíjení, odhady | `sensor.car_battery_level` |
| Detekce kabelu | jen zda je kabel připojený | `binary_sensor.car_plug` |
| Detekce nabíjení | jen zda nabíjení probíhá | `binary_sensor.car_charging` |
| Entita s chybou | nepovinná; jen když vůz hlásí chyby nabíjení samostatnou entitou | `sensor.car_fault` |
| Výkon do baterie | užitečný výkon | `sensor.car_battery_power` |
| Čítač energie do baterie | užitečná energie | `sensor.car_charged_energy`; když ho vůz nemá, nech prázdné |
| Čas poslední telemetrie | pozná zastaralé údaje | `sensor.car_last_updated` |
| Vynutit aktualizaci dat | čerstvé údaje při připojení, startu a konci | `button.car_refresh` |
| Poloha | nepovinná kontrola zóny, viz níže | doporučuji nechat prázdné |
| Spustit nabíjení | použije se, když se vůz 45 s po zapnutí nabíječky nerozjede | `button.car_start_charging` |
| Využitelná kapacita | odhady a užitečná energie | 60 kWh |
| Počet fází palubní nabíječky | přepočet proudu na výkon | podle technických údajů vozu |

### Nabíječka

| Pole | K čemu je | Příklad |
|---|---|---|
| Spínač | start a stop; místo něj lze použít tlačítka | `switch.wallbox` |
| Detekce kabelu | jen zda je kabel připojený | `sensor.wallbox_connection` |
| Detekce nabíjení | jen zda nabíjení probíhá | `sensor.wallbox_state` |
| Entita s chybou | nepovinná; jen když nabíječka hlásí chyby samostatnou entitou | `sensor.wallbox_fault` |
| Výkon | poskytnutý výkon; lze vynechat, když máš čítač energie | `sensor.wallbox_power` |
| Čítač energie | celkové kWh nebo kWh za relaci; lze vynechat, když máš výkon | `sensor.wallbox_energy` |
| Proud, napětí | jen zobrazení | `sensor.wallbox_current`, `sensor.wallbox_voltage` |
| Řízení nabíjecího proudu | omezovač; rozsah proudu se načte z entity | `number.wallbox_current_limit` |
| Zapojené fáze | přepočet proudu na výkon | 3 |

W a Wh se převádějí na kW a kWh. Entita bez jednotky se čte jako kW, respektive kWh.

### Výkon a energie

Stačí jedna z těchto hodnot, ostatní integrace dopočítá:

| Máš | Dopočítá se |
|---|---|
| okamžitý výkon | kWh za relaci i celkem |
| celkové kWh | kWh za relaci a výkon |
| kWh za relaci, po které se čítač vynuluje | kWh celkem a výkon |

Měřená hodnota má vždy přednost. Výkon z čítače je průměr zhruba za posledních 5 minut. Objeví se, až se čítač po začátku nabíjení aspoň dvakrát změní, a čím hrubší kroky čítač má, tím později a méně přesně. Pokud senzor výkonu ukazuje nesmysly, nech jeho pole prázdné.

Začátek a konec nabíjení se z čítače nepoznají. K tomu slouží detekce nabíjení, výkon nebo proud, a pokud chybí, spínač.

Stejně to funguje u vozu pro výkon a energii do baterie.

### Kabel a nabíjení

Každá entita odpovídá jen na jednu otázku. V dalším kroku určíš, co znamenají její stavy:

- **Kabel:** vyber stavy pro připojený a odpojený kabel. Stavy, které o kabelu nic neříkají, vynech.
- **Nabíjení:** vyber jen stavy, při kterých nabíjení probíhá. Všechny ostatní znamenají, že neprobíhá. U nabíječky můžeš navíc určit stav „dokončeno“, relace se pak ukončí bez čekání na přestávku.
- **Chyba:** nepovinná, viz [Chyby](#chyby). Vybírá se u každé entity, která chybu hlásí.

Pokud zařízení hlásí kabel i nabíjení jednou entitou, vyber ji v obou polích. Stavy nabíjení a chyby pak zadáš jen v části Nabíjení. Připojený kabel při nabíjení a po jeho dokončení si integrace odvodí sama.

Každý stav má jen jeden význam. Když ho přidáš do jiného pole, z původního se při uložení odebere. Obvyklé stavy, včetně stavů nabíječek Tuya, se předvyplní. Chybějící hodnotu můžeš napsat ručně.

Výsledek vznikne z kombinace obou odpovědí nabíječky:

| Kabel | Nabíjení | Vyhodnocení |
|---|---|---|
| připojený | probíhá | vůz se nabíjí |
| připojený | neprobíhá | vůz je připojený a nenabíjí |
| odpojený | neprobíhá | bez vozu |
| odpojený nebo neznámý | probíhá | vůz se nabíjí, údaj o kabelu se opozdil |
| neznámý | neprobíhá | neví se, vůz se automaticky nepřiřadí |

Stav, který není v žádném poli, znamená „neznámý“, ne „odpojený“. Probíhající relace ani přiřazení vozu se jím nezruší. Pole **Odpojený** můžeš nechat prázdné. Odpojený je pak každý stav, který není připojený, nabíjení, dokončeno ani chyba. Pokud entita hlásí i přechodné stavy, pole raději vyplň, jinak by takový stav ukončil nabíjení. Nedostupná entita znamená vždy „neznámý“.

### Co se stane, když entita chybí

| Chybí | Důsledek |
|---|---|
| SOC vozu | nelze použít cílové SOC, zůstává cíl v kWh |
| kapacita baterie | bez odhadu konce; užitečná energie jen z čítače nebo výkonu vozu |
| kabel i stav nabíjení vozu | vůz vybereš ručně; automaticky se přiřadí, jen když je jediný a host je zakázaný |
| detekce kabelu nabíječky | vůz se rozpozná až při nabíjení |
| tlačítko pro aktualizaci | použijí se údaje, které vůz pošle sám |
| čítač energie nabíječky | energie se počítá z výkonu |
| výkon nabíječky | výkon se počítá z čítače energie |
| čítač i výkon nabíječky | bez poskytnuté energie |
| spínač i tlačítka nabíječky | integrace jen sleduje; při dosažení cíle pošle událost `ev_charging_stop_required` |
| řízení proudu | omezovač umí jen zapnout a vypnout |

Entity, které by neměly z čeho vzniknout, se nevytvoří.

## Jak to funguje

**Zařízení.** Nabíječka i vůz ukazují své vlastní údaje, ovládání a součty. Údaje o probíhajícím nabíjení, spočítané z obou, má zařízení **Nabíjení**. Každá nabíječka má jedno stálé, entity v Home Assistantu totiž nemohou vznikat a mizet s každým nabíjením. Mimo nabíjení jsou jeho hodnoty neznámé. Skončená nabíjení jsou v historii.

**Propojení vozu a nabíječky.** Vůz se přiřadí automaticky ve dvou případech:

1. **Časová shoda.** Vůz i nabíječka ohlásí připojení, nebo začátek nabíjení, v rozmezí nejdelší odezvy. Shoda musí být jednoznačná.
2. **Zbývající dvojice.** Zbývá jediný připojený vůz a jediná obsazená nabíječka. Použije se jen u nabíječky se zakázaným hostem a jen když je stav všech ostatních známý.

Při zbývající dvojici se ověřuje i nabíjení. Vůz, který se nabíjí, zatímco nabíječka déle než nejdelší odezvu nenabíjí, je připojený jinde a vyřadí se. Opačný rozdíl může být jen zpožděná zpráva z vozu, proto se s přiřazením počká. Výjimkou je jediný nastavený vůz, ten se přiřadí hned.

Jinak se nic neodhaduje a vůz vybereš v entitě **Výběr vozu**. Volba platí do odpojení kabelu.

Totéž jde i od vozu. **Výběr nabíječky** ukazuje nabíječku, ke které je vůz přiřazený, a dovolí vybrat jinou. „Automaticky“ znamená, že přiřazený není. Nabíječku, která hlásí odpojený kabel, vybrat nejde. **Spustit nabíjení** u vozu použije přiřazenou nabíječku. Když vůz přiřazený není, použije ji jen tehdy, když připadá v úvahu jediná, jinak tě vyzve k výběru.

**Nejdelší odezva** se nastavuje zvlášť u vozu i nabíječky, výchozí je 180 s. Platí delší z obou hodnot. Porovnává se čas, kdy se změna objevila v Home Assistantu, ne časové razítko z vozu. Nastav ji podle nejpomalejšího běžného hlášení. Delší odezva zvyšuje šanci, že se dvě události blízko sebe nerozliší a vůz bude nutné vybrat ručně.

**Host** je vůz, který v integraci není nastavený. Nemá SOC, kapacitu ani cíl v procentech, lze mu ale zadat cíl v kWh.

Spustíš ho tlačítkem **Nabíjet hosta** u nabíječky, nebo akcí `start_charging` s `guest: true`. Obyčejný start ho také nabije, jen se dál hledá shoda s nastaveným vozem. Označení hosta platí do odpojení kabelu.

Hosta povolíš v hlavním nastavení integrace, výchozí je zapnuto. U jednotlivé nabíječky ho lze zakázat.

- Host povolený: nerozpoznaný vůz se nabíjí a do historie se zapíše jako host. Vznikne zařízení **Host** s počtem nabíjení, energií z nabíječek, dobou a posledním nabíjením. Průběh ukazuje zařízení **Nabíjení**. Když hosta zakážeš, zařízení zmizí, součty zůstanou uložené.
- Host zakázaný: nerozpoznané nabíjení se po 5 minutách zastaví, při delší nastavené odezvě po jejím uplynutí. Tlačítko ani volba hosta se nezobrazí.

**Poloha** není podmínkou nabíjení ani párování. Pokud ji u vozu vyplníš, automaticky se nepřiřadí vůz, který je mimo zónu nabíječky. Zóna se volí u nabíječky, výchozí je domov. Platí přesně její poloměr, bez přídavků. Pokud GPS v garáži ukazuje jinam, vytvoř větší zónu. Smysl má hlavně tehdy, když vůz nabíjíš i jinde. Zastaralá poloha může přiřazení zdržet, proto ji pro začátek nech prázdnou.

**Start.** Tlačítkem nebo akcí, zapnutím nabíječky mimo integraci, nebo z vozu. Nabíjení, které začal vůz sám, integrace pozná podle nabíječky a vůz k ní přiřadí podle časové shody.

Tlačítko startu vozu je nepovinné. Použije se ve třech případech:

- Nabíječku nejde z Home Assistantu spustit. Když se pak nabíjení nerozběhne do 5 minut, při delší nastavené odezvě po jejím uplynutí, pokus skončí.
- Vůz se do 45 s po zapnutí nabíječky nerozjede sám.
- Není jasné, u které nabíječky vůz je, a některá z nich může už dodávat proud. Nabíječka se pak najde podle začátku nabíjení.

Při startu z integrace se nejvýš 30 s čeká na čerstvé údaje vozu.

**Konec.** Dosažený cíl, stop, vypnutí spínače, odpojení kabelu, dokončené nabíjení, nebo přestávka delší než nastavená doba (výchozí 30 minut). Když vůz přestane posílat údaje, SOC se odhadne z dodané energie, aby se nabíjení nezastavilo pozdě nebo vůbec.

**Cílové SOC** se nastavuje u vozu a platí pro každé jeho nabíjení, i spuštěné přímo na nabíječce. Hodnota 100 % znamená, že konec řídí vůz.

**Vypnutí** se opakuje, dokud ho spínač nepotvrdí. Po třech neúspěších se objeví hlášení v Opravách.

**Poskytnutá a užitečná energie.** Poskytnutá je z nabíječky. Užitečná je z čítače vozu; když chybí, z rozdílu SOC a kapacity, a nakonec z výkonu vozu. Použitý způsob je v atributu `source`. Při SOC po celých procentech je u baterie 60 kWh přesnost zhruba ±0,6 kWh, u krátkých nabíjení je proto účinnost jen orientační.

## Chyby

| Chyba | Co se stane |
|---|---|
| nabíječky | nabíjení skončí a do odeznění nejde spustit nové ani přiřadit vůz |
| vozu | totéž, ale jen pro tento vůz |

U vozu vyber jen stavy, které brání nabíjení. Obecné chyby vozu do integrace nepatří.

Nabíjení ukončí až chyba, která trvá aspoň 10 sekund. Nové nabíjení se nespustí hned od jejího začátku. Když je entita s chybou nedostupná, platí poslední známý stav.

Nabíječku, kterou zapnula integrace, chyba také vypne, aby se po odeznění nezačalo nabíjet bez dozoru. Nabíjení pak spusť znovu.

Chyba má přednost před ostatními stavy. Integrace nenahrazuje ochrany v nabíječce ani ve voze.

## Notifikace

Zapínají se v nastavení integrace. Lze hlásit chybu, začátek a konec nabíjení a potřebu zastavit nabíjení ručně, volitelně i s energií, dobou a stavem baterie.

- **Příjemci** jsou entity `notify`, jedna nebo více. Navíc lze zapnout panel Oznámení v Home Assistantu.
- **Mobilní aplikace a panel Oznámení:** každá notifikace má stálé ID, nová tedy nahradí starou. Chyba zmizí, když odezní. Začátek nabíjení nahradí jeho konec, a pokud konec nehlásíš, notifikace zmizí. Konec zůstane do dalšího nabíjení.
- **Ostatní příjemci**, například Telegram, dostanou běžnou zprávu. Entity `notify` v Home Assistantu nahrazení ani odstranění neumějí.
- Konec se ohlásí po načtení posledních údajů vozu, nejvýš za 3 minuty.

ID mají tvar `ev_charging_fault_…`, `ev_charging_session_…` a `ev_charging_stop_…`, na konci je ID vozu nebo nabíječky.

## Omezovač celkového příkonu

Volitelně v **Konfigurovat** na stránce integrace:

- **Pevná hodnota:** součet všech nabíječek nepřekročí zadané kW.
- **Podle entity:** entita říká, kolik kW nebo W lze ještě odebrat. Výchozí volba předpokládá, že hodnota už nabíjení započítává, například limit minus měření na přívodu domu. Integrace si pak příkon nabíječek přičte zpět.

Výkon se dělí rovnoměrně. Proud se snižuje hned a zvyšuje po minutě. Pokud nestačí ani na nejnižší proud, nabíjení se pozastaví a po dvou minutách dostatku pokračuje ve stejné relaci. U nabíječky 8–16 A na třech fázích je minimum asi **5,5 kW**. Když entita s výkonem vypadne, běžící nabíječky klesnou na minimum a nové nezačnou.

Omezovač nenahrazuje jistič ani ochranu v nabíječce. Reaguje se zpožděním měření a příkazů.

## Historie a statistiky

- Zařízení každého vozu i nabíječky má celkový počet nabíjení, energii a dobu. Home Assistant z nich vede dlouhodobé statistiky, takže v kartě *Graf statistik* uvidíš dny, měsíce i roky.
- **Poslední nabíjení** má v atributech celý záznam: vůz, nabíječku, SOC, energie, dobu, účinnost a důvod konce.
- Akce `ev_charging.get_history` vrátí záznamy a souhrny podle vozů a nabíječek za zvolené období. Ukládá se posledních 2000 nabíjení, celkové součty se nemažou.

Záznam po skončení počká nejvýš 3 minuty na poslední údaje vozu.

Karta s posledními nabíjeními (entity_id si ověř ve své instalaci):

```yaml
type: markdown
content: |
  | Začátek | Vůz | Nabíječka | kWh | SOC |
  |---|---|---|--:|---|
  {% for s in state_attr('sensor.ev_charging_running_sessions', 'sessions') or [] -%}
  | {{ as_local(as_datetime(s.start)).strftime('%d.%m. %H:%M') }} | {{ s.car or 'neznámý' }} | {{ s.charger }} | {{ s.energy_provided }} | {{ s.start_soc }} → {{ s.end_soc }} % |
  {% endfor %}
```

## Akce a události

Vůz a nabíječku lze zadat názvem, YAML je tak čitelný a přenositelný.

```yaml
action: ev_charging.start_charging
data:
  charger: Wallbox
  car: Moje auto   # nepovinné; pro hosta místo toho guest: true
  target_soc: 80          # nepovinné, jen pro toto nabíjení
  target_energy: 20       # nepovinné, kWh z nabíječky
```

| Akce | Účel |
|---|---|
| `start_charging`, `stop_charging` | start a stop |
| `set_target` | změna cíle probíhajícího nabíjení |
| `assign_car` | `mode: manual` s vozem, `auto` nebo `guest` |
| `get_history` | historie a souhrny |

Události: `ev_charging_session_started`, `ev_charging_session_finished`, `ev_charging_stop_required`.

Vlastní pravidla a jinak formulované notifikace patří do packages, příklad je v `packages/ev_charging_example.yaml`. Nezapínej stejné notifikace na obou místech, přišly by dvakrát.

## Rozhraní pro řízení zvenku

Pro samostatný modul FVE a spotu. Integrace na něm nijak nezávisí.

- přepínač **Nabíjení povoleno**: vypnutí nabíjení pozastaví, ale relace trvá; po zapnutí pokračuje,
- číslo **Požadovaný proud**: proud nastavený v nabíječce, v rozsahu řídicí entity. Zapíše se hned a změna přímo v nabíječce se převezme. Pokud nabíječka hodnotu do minuty nepřijme, vrátí se skutečná. Při nabíjení s omezovačem je to horní mez a skutečný proud je v atributu `charger_current`.

Omezovač příkonu má před požadovaným proudem vždy přednost.

Přehled změn je v [CHANGELOG.md](CHANGELOG.md).

## Vývoj a vydávání verzí

Změny se připravují ve větvi `dev`, plné verze vycházejí z `main`. Číslo verze je v `manifest.json`, popis změn v `CHANGELOG.md`.

1. **Beta:** v **Actions → Prepare release → Run workflow** vyber větev `dev` a typ `beta`. Vznikne například prerelease `v0.4.1-beta`.
2. **Plná verze:** slouč `dev` do `main`, spusť stejný workflow z větve `main` s typem `full`. Vznikne `v0.4.1`.

Workflow nejdřív spustí všechny kontroly. Když projdou, vydání rovnou zveřejní se značkou, názvem i popisem. Pro další betu je potřeba zvýšit číslo verze.

Testy se spouštějí takto, pro používání integrace nejsou potřeba:

```bash
uv venv --python 3.14
uv pip install --no-deps -r tests/requirements.txt
.venv/bin/python tests/run.py
```

## Licence

Copyright (C) 2026 radimvejda

Tento program je svobodný software. Můžeš ho šířit a upravovat za podmínek [GNU General Public License](LICENSE) verze 3 nebo, podle vlastní volby, kterékoli pozdější verze. Je poskytován bez jakékoli záruky.

Zasláním příspěvku ho licencuješ pod GPL-3.0-or-later a souhlasíš, že vlastník projektu ho může v budoucnu jako součást tohoto projektu vydat i pod licencí MIT.
