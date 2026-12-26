# Fable · Andre runde med modularisering av Verrun

Du overtar etter første manuelle runde. Les [rapporten fra første runde](REFAKTORERING-MOTOR-2026-12-25.md) og `AGENTS.md` først. Gjennomfør tre prioriterte, manuelle grep i Python. Målet er at en utvikler skal kunne finne stedet der en ny funksjon hører hjemme, forstå rekkefølgen og endre én atferd uten å lese resten av motoren.

## Ramme for bruk

- Bruk Claude Fable. Mål forbruket i prosentpoeng i både ukeskvoten for Fable og ukeskvoten for alle Claude-modeller på samme konto. Grensen gjelder det vinduet som først nærmer seg den. Noter startnivå og tidspunkt. Sikt mot høyst 5 prosentpoeng totalt. **Absolutt øvre grense er 6 prosentpoeng**, inkludert rapporten. En nedgang fra 80 % igjen til 75 % igjen er 5 prosentpoeng.
- Du kan bruke målinger fra den som styrer Claude Code med `/usage`. Sjekk måleren før analyse, før og etter hvert grep, ved større kontekstskifter og før rapporten. Stopp nytt arbeid i god tid før 5. Sett av resten til verifisering og rapport. Ved manglende, utdatert eller nullstilt måler, eller usikkerhet om neste kall får plass, stans og oppgi hva som er klart. Delte kontoer kan ha annet forbruk samtidig. Ikke trekk det fra.
- Ingen betalt tilleggsbruk, modellbytter, underagenter eller nye Verrun-oppgaver. Kjør tester og statiske sammenligninger lokalt uten modellkall. Les relevante utsnitt med `rg`, `git log`, `git diff` og `ast`. Ikke last hele repoet inn i konteksten. Før korte notater underveis så rapporten kan ferdigstilles innenfor grensen.

## Før du redigerer

1. Bruk en egen ren arbeidskopi av refaktoreringscommiten eller en nyere `origin/main` som inneholder den. Sjekk `git status -sb`, `git rev-parse HEAD` og de siste 30 commitene. Bevar andres arbeid. Ikke endre hovedkopien, installer motoren eller push.
2. Bekreft at `workflow_implementation.py`, `cli_inspect.py`, `cli_worktree.py`, `status_views.py` og `candidate_views.py` finnes. Etter første runde er `workflow.py` 1 961 linjer, `main.py` 1 996 og `views.py` 1 195. Mål på nytt hvis utgangspunktet har flyttet seg.
3. Finn de største metodene, hvilke beslutninger som endres sammen og hva testene importerer eller erstatter med `patch`. Velg og begrunn **nøyaktig tre tiltak** i prioritert rekkefølge, ett for hver hovedfil. Vektlegg kontrollflyt, endringsfrekvens, risiko og et klart ansvar. Bruk forslagene nedenfor som utgangspunkt. Velg en bedre grense hvis koden tilsier det.

## Foreslått struktur og ansvar

Behold de tre inngangene direkte i `src/verrun/`. Gi hvert område én grunn undermappe med et eget navn, tom `__init__.py` og helst to eller tre presist navngitte moduler. Unngå at en pakke og en eksisterende Python-fil får samme importnavn. Dette er en skisse, ikke et krav om å opprette alle filene.

```text
src/verrun/
  workflow.py
  workflow_steps/
    refinement.py
    quality_evidence.py
  main.py
  cli_commands/
    task_run.py
    approvals.py
  views.py
  task_views/
    approvals.py
    next_step.py
```

### 1. Arbeidsflyt, bevis og verifisering

- La `Workflow.advance`, `_advance` og `implement` fortsatt vise rekkefølgen og grensene for godkjenning. Den første runden reduserte `implement` fra 384 til 28 linjer.
- Undersøk `quality_summary`, valg av riktig kontrollpunkt, `gate_line` og `red_line`. Skill innhenting og validering av verifiseringsgrunnlag fra tekst til sluttvurdering. Kontroller spesielt gjenopptak, tidligere forsøk, riktig kandidat og RED før endring. Vurder presisering og gjenbruk av forslag i `_refine` og `suggested_refinement` som en annen naturlig enhet.
- Bevar eksakte krav til godkjent testkode, bekreftede feil, byggemiljø, innholdshash, omkjøring og budsjett. Se `test_preserve_workflow.py`, `test_green_method_proof.py`, `test_quality_checks.py`, `test_empty_scope_retry.py` og `test_technology_boundary.py`. Ingen teknologiavhengige beslutninger skal snike seg inn i nye generelle moduler.

### 2. Kommandoer, tillatelser og kjøring

- Hold `main`, `run`, argumentbehandling og den overordnede rutingen synlig i `main.py`. `_main` ble redusert fra 702 til 154 linjer sist.
- Undersøk `_task_command`, `_locked_command`, `_execute_locked` og `_advance_task` sammen med `_Invocation`. Skill ut en sammenhengende kjøring av én oppgave. Vurder om `Auto`, budsjett og eiergodkjenninger har en egen tydelig grense. La terminalvalg og eierens faktiske svar nå riktig funksjon ved kjøretid.
- Ta vare på låsing, ny innlesing av tilstand etter låsing, tidlige returer, lagring i `finally`, avbrudd og alle returkoder. En nektet import eller et oppslag skal aldri bokføres som et nytt motorstopp. Bevar `main.flow_for`, `main.emit`, `main.terminal_answer` og øvrige brukte erstatningspunkter. Se særlig testene for automatisk kjøring, terminal, godkjenning, rapport og gjenopptak.

### 3. Beslutninger og presentasjon

- Behold et lite offentlig grensesnitt i `views.py`. Skill logikken som foreslår neste steg fra det som formaterer beslutningen. Vurder `following`, kvoteråd og ny godkjenning ved endret grunnlag, eller `approval_summary` med de ulike godkjenningsformene.
- Bygg videre på `status_views.py` og `candidate_views.py`. Bevar felles datagrunnlag for terminal, JSON, IDE og Markdown. Bekreft at en utilgjengelig fil eller et mislykket sammendrag fortsatt kan stoppe godkjenning trygt. Sjekk `views.identity`, `views.test_update_lines` og øvrige dynamiske oppslag i testene.
- Unngå duplisering og sirkulære importer. La nye moduler få smale, eksplisitte avhengigheter. Bruk en klasse når flere operasjoner faktisk deler tilstand. Velg vanlige funksjoner for rene beregninger. Behold nødvendige offentlige navn og signaturer. Unngå nye generelle hjelpefiler, dynamiske importtriks og store samlinger av videresendingsmetoder.

## Akseptanse og bevis

Flytt reell logikk fra alle tre hovedfilene. Samlet antall linjer kan øke. Mål størrelsen på de største funksjonene og filene før og etter. Ingen linjekvote skal gå foran lesbarhet, funksjonalitet eller sikkerhet.

- Python 3.11+, kun standardbibliotek. Bevar eksisterende tester og testdekning. Legg til små, selvstendige karakteriseringstester som også består før flytting. Se `tests/test_engine_boundaries.py`. Ingen svekkede tester, slettede test-ID-er, nye hopp, reelle tilbydere eller nettverkskall i testene.
- Sjekk både direkte og indirekte importer. Sammenlign `rules.guarded_sources()` og `policy_hash()` før og etter. La beskyttede filer, prompter, golden-filer, standardinnstillinger, pakkekonfigurasjon og CI ligge. Ved uventet endring i godkjenningsgrunnlaget må grensen for uttrekket justeres.
- Kjør relevante tester etter hvert grep. Kjør hele suiten parallelt fra repoets rot på Mac for ferdig kode. Gjenbruk en eksisterende parallell GREEN bare hvis den gjelder nøyaktig samme kode. Ved global Git-regel som ignorerer `.gitignore`, bruk midlertidig `HOME` og `XDG_CONFIG_HOME` som i rapporten.

```sh
python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
git diff --check
```

Kontroller i XML at det faktisk kjørte tester, at failures, errors og skipped er null og at alle opprinnelige test-ID-er fortsatt er med. Kontroller nye filer separat. Hvis linje- eller grendekning ikke er målt, si det. Samme antall tester er ikke en dekningsmåling. Sammenlign representative CLI-svar, JSON, stderr og returkoder, samt at nye pakker virker fra installert hjul i et midlertidig miljø. Bruk aldri den aktive installasjonen som testmål.

## Leveranse

Skriv `docs/FABLE-RAPPORT-MODULARISERING-2026-12-25.md` på norsk med start-SHA, de tre prioriteringene og hvorfor, hva som flyttet hvor, før/etter-tabell, et lite avhengighetsdiagram, testbevis, kompatibilitet, gjenstående risiko og faktisk kvotebruk. Oppgi hva som eventuelt ble utsatt ved stopp. Avslutt med en kort oppsummering i chatten og stien til rapporten. La endringene være lokale i din egen arbeidskopi til eieren har vurdert dem.
