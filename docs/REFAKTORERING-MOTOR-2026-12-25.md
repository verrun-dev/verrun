# Tre manuelle grep i Verrun-motoren

25. desember 2026 · Lokal arbeidskopi `387ac59` · Kontroll mot `origin/main` på `4f1c93e`

De tre største Python-filene i motoren gikk samlet fra **6 272 til 5 152 linjer** (−17,9 %). Den viktigste endringen er at det nå går an å lese rekkefølgen på en kjøring uten samtidig å måtte lese alle detaljene om skriving, verifisering og sluttvurdering.

## Hvorfor denne rekkefølgen

Jeg sammenholdt filstørrelse og ansvar med endringer i de siste 30 commitene til og med `4f1c93e`. Tallene for tillegg og sletting er summen av Git-statistikken per commit, så samme linje kan være med flere ganger.

| Prioritet | Fil | Commits | Tillegg / sletting | Før | Etter | Reduksjon |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | [workflow.py](../src/verrun/workflow.py) | 5 | +37 / −27 | 2 420 | 1 961 | 19,0 % |
| 2 | [main.py](../src/verrun/main.py) | 4 | +86 / −45 | 2 249 | 1 996 | 11,2 % |
| 3 | [views.py](../src/verrun/views.py) | 4 | +184 / −74 | 1 603 | 1 195 | 25,5 % |

`build_profiles.py` ble også endret fem ganger, men er på 348 linjer. `initialize.py` ble endret fire ganger og er på 1 361 linjer. Jeg prioriterte de tre større filene fordi de også samlet flere ulike typer arbeid.

1. **Arbeidsflyt først.** `95920df`, `b82f05f` og `938e749` endret hvem som skal rette feil, hvilket grunnlag som følger en vurdering og hvordan motoren bevarer tester. Feil i rekkefølgen kan påvirke hva som godkjennes. `Workflow.implement` gikk fra 384 til 28 linjer. Testskriving, RED, implementasjon og GREEN har nå hver sin funksjon i [workflow_implementation.py](../src/verrun/workflow_implementation.py). Planvurdering og revisjon ligger i [workflow_plan.py](../src/verrun/workflow_plan.py). Sluttvurdering, samlede endringskrav og læringsforslag ligger i [workflow_reviews.py](../src/verrun/workflow_reviews.py).
2. **Kommandolinjen deretter.** `2b924b1`, `924adf3` og `17646bd` la ansvar for kontrollgrensesnitt, terminal og registrering i samme fil. `_main` gikk fra 702 til 154 linjer. Oppslag og låsing skjer i `_task_command`. `_locked_command` håndterer stopp og lagring. `_execute_locked` og `_advance_task` utfører kommandoen. [cli_inspect.py](../src/verrun/cli_inspect.py) håndterer status, visning og rapporter. [cli_worktree.py](../src/verrun/cli_worktree.py) håndterer diff, sammenligningskopier og arbeidsmapper for IDE. Godkjenningsspørsmålene ligger fortsatt i kommandolinjen.
3. **Visninger til slutt.** `d72c81a`, `4a05330`, `af42094` og `3bd3e8e` endret kvoteråd, status og neste handling. Filen hadde størst endringsvolum av de tre. `views.py` avgjør fortsatt hvilken handling brukeren bør få foreslått. [status_views.py](../src/verrun/status_views.py) formaterer ferdige statusdata. [candidate_views.py](../src/verrun/candidate_views.py) leser og viser endringene, testresultatene og vurderingene. [metrics.py](../src/verrun/metrics.py) henter diffleseren direkte derfra.

## Hvor ligger ansvaret nå?

Pilene viser utvalgte importer. Eksisterende funksjoner kan fremdeles kalles via de gamle modulene.

```mermaid
flowchart LR
    M[main.py] --> W[workflow.py]
    W --> P[workflow_plan.py]
    W --> I[workflow_implementation.py]
    W --> R[workflow_reviews.py]
    M --> C[cli_inspect.py]
    M --> D[cli_worktree.py]
    C --> V[views.py]
    D --> V
    V --> S[status_views.py]
    V --> K[candidate_views.py]
    B[metrics.py] --> K
```

De tre hovedfilene har 1 120 færre linjer. Når vi tar med de nye modulene, importene og forklaringene i koden, har produksjonskoden samlet vokst med **171 linjer**. Det er fortsatt rundt 2 000 linjer i både `main.py` og `workflow.py`.

## Kontroll av funksjonalitet

| Parallell fullkjøring med refaktoreringen | Bestått | Feil | Hopp |
| --- | ---: | ---: | ---: |
| Lokal arbeidskopi på `387ac59` | 3 379 | 0 | 0 |
| Separat kopi på `4f1c93e` | 3 359 | 0 | 0 |

Jeg sammenlignet kilde, klasse og testnavn før og etter. Alle de 3 373 opprinnelige testene er med i den lokale suiten. Seks kom til. Forskjellen mellom kopiene er 27 lokale tester i `test_validate_prompt_guide.py` og sju tester på den nyere revisjonen, fire i `test_green_requirements.py` og tre i `test_project_start.py`. De 12 Python-filene i refaktoreringen var identiske i begge kopiene.

- De seks nye [regresjonstestene](../tests/test_engine_boundaries.py) besto også på den opprinnelige koden. De dekker blant annet rekkefølgen ved ny testkjøring, avvist sluttvurdering, JSON for diff og gamle GREEN-resultater.
- 25 kommandokjøringer på et syntetisk prosjekt ga identiske returkoder og byte for byte identisk tekst på standardutdata og standardfeil på `4f1c93e` med og uten endringene. Prøven omfattet 22 vellykkede kjøringer og tre forventede feil.
- En sammenligning av syntakstrær viste uendret kode i alle 84 opprinnelige visningsfunksjoner. Alle 100 metodene som var definert direkte på `Workflow`, beholdt signaturene. Koden i de sju utskilte stegene var lik etter at jeg tok hensyn til at `self` heter `flow` i fire av dem.
- Alle 59 Python-filer som `guarded_sources()` omfatter, hadde samme kontrollsummer før og etter. Prompter og referansefilene i `tests/golden/prompts/` er urørt. I et syntetisk Python-prosjekt var `policy_hash()` lik før og etter for både Fast og Standard.
- `git diff --check` var ren. Jeg kontrollerte også de nye filene i en midlertidig Git-indeks. Alle 12 endrede og nye Python-filer kan leses med Python 3.11-grammatikken. Testene kjørte med Python 3.14.3.

### Testmiljø

Den første parallellkjøringen på uendret lokal kode kjørte 3 373 tester. Tre feilet fordi den globale Git-konfigurasjonen ignorerte `.gitignore` i midlertidige testprosjekter. Jeg bekreftet regelen med `git check-ignore -v`. Alle 137 testene i de berørte filgruppene besto på uendret kode med en midlertidig hjemmemappe. Jeg brukte samme isolasjon for sluttkontrollen, uten å endre det globale Git-oppsettet.

Jeg kjørte hele suiten parallelt fra repoets rot på Mac. Kommandoene under avgrenser miljøendringene til testkjøringen.

```sh
(
  export HOME="$(mktemp -d -t verrun-test-home)"
  export XDG_CONFIG_HOME="$HOME/.config"
  python3 -B src/verrun/unittest_junit.py --output build/tests.xml --jobs 0 --discover tests
)
```

## Avgrensning

Jeg gjorde endringene manuelt i Python, uten å kjøre en Verrun-oppgave. Arbeidskopien hadde egne endringer og lå to commits bak `origin/main`. Begge de nyere commitene ble kontrollert i en separat kopi. Ingen eksisterende tester, personlige innstillinger eller lokale dokumentendringer ble overskrevet. Endringene ligger lokalt uten commit eller push. Jeg lot den installerte motoren stå urørt og brukte ingen ekte modelltilbydere i testene.

Jeg tolket stoppgrensen som 65 % gjenværende ukeskvote. Måleren viste 71 % igjen ved start og ved siste kontroll. Arbeidet ble avsluttet da de tre grepene var ferdige.
