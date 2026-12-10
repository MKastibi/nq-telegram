# NQ1! Telegram-nieuwsassistent

Dit lokale Python-prototype volgt gratis officiële bronnen voor de E-mini Nasdaq-100-futures. Het stuurt een waarschuwing tien minuten vóór een geplande publicatie en een Nederlandstalig NQ-rapport zodra het publicatienieuws oppikt. Je ontvangt X-berichten via de X-app zelf.

## Eerst lokaal proberen

Vereist macOS of Linux, Python 3.10 of hoger, de tijdzonedatabase van het systeem en curl 7.84 of hoger. Voor het lokale voorbeeld zijn geen accounts, sleutels of downloads nodig.

```sh
cd "$HOME/Documents/ChatGPT/Agents/nq-telegram"
python3 -m nq_alerts demo
python3 -m nq_alerts doctor
python3 -m nq_alerts agenda
python3 -m nq_alerts watch --once
```

Voer de opdrachten uit vanuit de map `nq-telegram`. `demo` speelt het Fed-besluit van 9 december en de CPI-publicatie van 10 november 2026 lokaal af. `doctor` controleert de bronnen en geeft een foutcode als een bron onbereikbaar is. `agenda` toont twee weken aan bekende geplande publicaties. `watch` zonder `--once` blijft draaien en toont de meldingen in de terminal. Lokale en Telegram-meldingen gebruiken elk een eigen SQLite-database.

## Telegram aansluiten

1. Maak bij [@BotFather](https://t.me/BotFather) een eigen bot met `/newbot`. Open de privéchat met die bot en stuur `/start`.
2. Ga in Terminal naar de projectmap. In de standaard zsh-shell op de Mac kun je je token verborgen invoeren.

   ```zsh
   cd "$HOME/Documents/ChatGPT/Agents/nq-telegram"
   read -rs 'NQ_TELEGRAM_BOT_TOKEN?BotFather-token: '
   printf '\n'
   export NQ_TELEGRAM_BOT_TOKEN
   python3 -m nq_alerts telegram-chat
   ```

   Heb je je token al geëxporteerd in deze terminal, dan volstaan de `cd`-opdracht en `python3 -m nq_alerts telegram-chat`.

3. Gebruik het ID van je eigen privéchat in dezelfde terminal en stuur een testbericht:

   ```sh
   export NQ_TELEGRAM_CHAT_ID='JOUW_NUMERIEKE_CHAT_ID'
   python3 -m nq_alerts telegram-test
   python3 -m nq_alerts run
   ```

Met `Ctrl+C` stop je de service. De officiële feeds en de Telegram Bot API volstaan voor deze persoonlijke opzet. [Telegram Bot API](https://core.telegram.org/bots/api) · [Telegram Bot FAQ](https://core.telegram.org/bots/faq)

## Op de achtergrond op je Mac

Stop eerst een eventuele voorgrondservice met `Ctrl+C`. Voer daarna vanuit de projectmap in dezelfde terminal waarin je Telegram-test werkte de installatie uit.

```sh
python3 -m nq_alerts.macos install
python3 -m nq_alerts.macos status
```

De achtergrondservice start zodra je je aanmeldt bij macOS en wordt opnieuw gestart als het proces stopt. Je mag Terminal sluiten. Houd de Mac wakker, online en aangemeld tijdens je sessies. Laat een MacBook aangesloten op voeding met het deksel open. Zet bij **Systeeminstellingen → Batterij → Opties** aan dat de Mac op netvoeding wakker blijft als het scherm uit is. [Apple — Sluimerinstellingen](https://support.apple.com/nl-nl/guide/mac-help/mchle41a6ccd/mac)

De installatie bewaart Telegram-gegevens lokaal in `~/Library/Application Support/NQ Telegram/telegram.json` met toegang voor je eigen macOS-account. De launchd-configuratie bevat geen Telegram-gegevens. Het logbestand staat in dezelfde map onder `service.log`.

```sh
tail -n 30 "$HOME/Library/Application Support/NQ Telegram/service.log"
python3 -m nq_alerts.macos stop
```

Voer `install` opnieuw uit na een codewijziging. Gebruik `python3 -m nq_alerts.macos install --config config.json` om je Lucid- of sessie-instellingen over te nemen. Als je de Mac wilt uitschakelen tijdens je sessies, heeft de bot een andere doorlopend bereikbare computer nodig.

## Wat de agent volgt

| Bron | Geplande waarschuwingen en nieuwsmeldingen |
|---|---|
| Fed | Rentebesluiten, notulen, relevante toespraken en geplande persconferenties. Als de Fed voor een persconferentie een tijd publiceert, linkt de herinnering naar de kalender. [Kalender](https://www.federalreserve.gov/newsevents/calendar.htm) · [Feeds](https://www.federalreserve.gov/feeds/feeds.htm) |
| BLS | CPI, banencijfers, PPI, JOLTS en ECI. Als de kalender onbereikbaar is, gebruikt het prototype de bijgeleverde, gedateerde kalender tot en met januari 2027. Voor CPI en de banencijfers kan de officiële Data API overnemen wanneer de verslagmaand bekend is. [Kalender](https://www.bls.gov/help/hlpical.htm) · [Feeds](https://www.bls.gov/feed/) · [Data API](https://www.bls.gov/developers/) |
| BEA | Kern-PCE en nationaal bbp. [Kalender](https://www.bea.gov/news/schedule/full) · [Feed](https://apps.bea.gov/rss/rss.xml) |
| ECB | Rentebesluiten en persconferenties. [Kalender](https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html) · [Feeds](https://www.ecb.europa.eu/home/html/rss.en.html) |
| NVIDIA | Resultaten, managementwissels en geselecteerd nieuws over overnames, grote investeringen of exportregels. Een geplande waarschuwing vereist een expliciet begintijdstip in de evenementenfeed. [Officiële feeds](https://investor.nvidia.com/investor-resources/rss/default.aspx) |

De agent controleert de nieuwsfeeds om de **25 seconden** en de kalenders om de vijf minuten. Hij stuurt ook relevant nieuws vóór of tussen de ingestelde sessies. De weekgrenzen volgen het gewone NQ-weekritme. Afwijkende CME-feestdagen en handelsuren zijn buiten deze prototypecheck. De tijdlabels gebruiken `Europe/Amsterdam`, `Europe/London` en `America/New_York`.

Elke melding geeft een nieuwsrisico en plausibele NQ-scenario’s op basis van het soort nieuws. Bekende kerncijfers worden uit de bron gehaald. Bij andere meldingen kan een kort Engels bronfragment staan. Deze eerste versie gebruikt vaste regels en heeft dus geen betaald taalmodel of live koersfeed nodig. De inschatting beschrijft het NQ-nieuwsrisico vóór of rond publicatie. Voor werkelijk prijsverloop blijft je grafiek de bron.

## Lucid en marktverwachtingen

Kopieer indien gewenst `config.example.json` naar `config.json` en start met:

```sh
python3 -m nq_alerts --config config.json run
```

- Kies `lucid_plan` uit `unknown`, `daily`, `pro` of `flex` en `lucid_phase` uit `unknown`, `evaluation`, `funded` of `live`. De standaard is **Lucid-status onbekend**. Pro en Flex worden voor evaluatie en funded volgens de gepubliceerde nieuwsregel beoordeeld. Bij Daily Funded kun je in `daily_high_impact` categorieën opnemen waarvan je bij Lucid hebt bevestigd dat ze als hoog USD-nieuws tellen, bijvoorbeeld `"cpi"`. Anders toont het rapport het venster voorwaardelijk. De controle gaat over de nieuwsregel. Algemene handelsuren, accountlimieten en eventuele aanvullende persoonlijke regels vallen buiten die check. [Algemene nieuwsregel](https://support.lucidtrading.com/en/articles/11404728-other-trading-activities) · [Daily Funded](https://support.lucidtrading.com/en/articles/15997244-luciddaily-funded-account)
- De standaard sessievensters zijn 08:00–16:30 Londense tijd en 09:30–16:00 New York-tijd. Pas ze aan je eigen tradingtijd aan in `sessions`.
- De gratis officiële feeds leveren meestal geen marktconsensus. Wie een verwachting beschikbaar heeft, kan in `consensus` per evenement een object met `metric`, `value` en `url` configureren. Het evenement-ID staat in de lokale logregel `melding=reminder:<id>`. Gebruik bijvoorbeeld `CPI m/m` voor de Amerikaanse maandinflatie. De agent vergelijkt alleen dezelfde maatstaf rond hetzelfde evenement.

## Controle vóór livegebruik

```sh
python3 -m unittest discover -s tests -v
```

De logs tonen de detectietijd en het tijdstip waarop Telegram de verzending accepteert. Bij een betrouwbare bronvermelding staat ook de brontijd in de log. BLS-Atomfeeds kunnen een tijd geven van vóór de officiële publicatie. Daarom gebruikt de melding waar mogelijk de BLS-kalendertijd en laat de latencylog de onbetrouwbare Atom-tijd weg. Het doel van **binnen 60 seconden** moet tijdens echte publicaties worden gemeten. Bij uitval of caching bij een bron kan de eerste melding later komen.

De lokale tests richten zich op historische replay, zomertijd, dubbele meldingen, getoonde correcties en de wachtrij bij een Telegram-fout. De service bewaart afgeleverde meldingen lokaal. Bij een onderbreking precies tussen acceptatie door Telegram en het opslaan daarvan kan een melding opnieuw verschijnen.
