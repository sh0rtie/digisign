# Signage

    pip install -r requirements.txt
    set ADMIN_PASSWORD=hemmelig        (cmd)   |   export ADMIN_PASSWORD=hemmelig   (Linux)
    python app.py

- Admin:   http://localhost:8080/admin   (brukernavn valgfritt, passord = ADMIN_PASSWORD)
- Visning: http://localhost:8080/display
- Data ligger i ./data (db.json + uploads/). Ta backup av den mappa.

## Skjermoppsett
Timeplan og beskjeder vises alltid. Finnes det YouTube-videoer, vises de til venstre (2/3 av
skjermen) med timeplan og beskjeder i en kolonne til høyre. Uten video (eller når den er
stoppet) fyller timeplan og beskjeder hele skjermen. Lang timeplan ruller automatisk.

## Logo
Last opp i admin (png, jpg, webp, gif eller svg, maks 10 MB). Velg plassering (fire hjørner, topp
midten eller bunn midten), gjennomsiktighet og størrelse (% av skjermbredden). Standard er nede til
høyre, 50 % gjennomsiktig, 10 % bredde. Logoen ligger oppå alt annet, også timeplanen.
Beskjeder ligger øverst i sidekolonnen og timeplanen under.

## Lyd og teksting
Videoene spilles med lyd (volum under Innstillinger, 0 = ingen lyd). Lyden kommer fra maskinen/skjermen
som kjører visningen, ikke fra Sonos, og kan overdøve musikken. 🔇/🔊 i admin slår lyden av og på
umiddelbart. Teksting er av som standard (kan slås på under Innstillinger).

Nettlesere blokkerer ofte automatisk avspilling med lyd. Starter videoen uten lyd, står det
"lyd blokkert av nettleseren" i admin: klikk én gang på visningssiden (på testmaskinen), så slås lyden på.
På kiosk-maskinen unngår du dette med flagget `--autoplay-policy=no-user-gesture-required`
(står i kommandoen under).

## Videoer og fjernstyring
Lim inn YouTube-lenker i admin (én per linje). Rekkefølge styres med pilene, eller huk av
"tilfeldig rekkefølge" under Innstillinger. Videoer som ikke kan bygges inn hoppes over.
Øverst i admin: ⏮ forrige, ⏸ pause, ▶ fortsett/start, ⏹ stopp, ⏭ neste, og "spill nå" per video.
Skjermen sjekker etter kommandoer hvert 1,5 sekund. Stopp-tilstand huskes av serveren.

## Google Calendar som timeplan
1. calendar.google.com -> Andre kalendere (+) -> Opprett ny kalender, f.eks. "Timeplan".
2. Kalenderinnstillinger -> "Integrer kalender" -> kopier "Hemmelig adresse i iCal-format".
3. Lim den inn i admin under Innstillinger.
4. Del kalenderen med de som skal redigere (Del med bestemte personer -> kan gjøre endringer).
Gjentakende timer, avlyste timer og heldagshendelser håndteres. Serveren henter kalenderen
hver 5. minutt. Den hemmelige adressen gir lesetilgang til alle som har den; kan
nullstilles i kalenderinnstillingene.

## Kiosk på mini-PC (Linux)
    chromium --kiosk --autoplay-policy=no-user-gesture-required --noerrdialogs http://localhost:8080/display
Start serveren og Chromium som systemd-tjenester med Restart=always.