# Verrun: Målarkitektur, SOLID (8 domenepakker), plugins og enklest mulig arbeidsflyt

26. desember 2026 · Utgangspunkt: `main` (`d5152d6`) og `codex/solid-26` (`35e8c16`) · Implementert trinn: **Etappe 1** (`carbon/solid-etappe1-26`)

Dette dokumentet samler målarkitekturen for **Verified Run (`verrun` 0.4.0)**:

1. SOLID-modularisering i **8 domenepakker** med før- og etter-diagrammer.
2. Åpen og trygg **plugin-arkitektur** for interne og eksterne GitHub-bidrag.
3. **Korte, tydelige og stabile prompter**, generiske standardroller og enklere `policy_hash`.
4. **Enklest mulig oppstart og daglig bruk** fra **Mac**, **Codex** og **`antigravity.google.com`**.

> **Sikkerhets- og styringsgrenser (beholdes uendret fra `docs/TILSTAND-2026-12-26.md`):**
>
> - Godkjenning, omfangskontroll, bevislesere og tilbydergrenser ligger fortsatt i den vernede kjernen (`guarded_sources()`).
> - Visning, statistikk, køforhåndsvisning og arbeidsflytorkestrering ligger **utenfor** `policy_hash`.
> - Ved avbrutt modellkall gjelder **M6**: kallet telles, og bare et menneske kan bekrefte videre kjøring med `verrun resume <ID>` i en interaktiv terminal.
> - `tmux`, `Tailscale` og `Agent of Empires` er **valgfrie** hjelpeverktøy. Direkte bruk fra terminal, Codex og `antigravity.google.com` fungerer uten dem.

---

## 1. Utgangspunkt og målt grunnlag

Ved `d5152d6` besto motoren av **152 Python-filer** (35 802 linjer), der **100 filer** lå flatt direkte under `src/verrun/`. `Workflow` arvet fra fem basisklasser (98 egne metoder og 95 arvede metoder), og `main.py` hadde 1 744 linjer. AST-analyse med både toppnivå- og funksjonslokale importer viste **4 sykliske avhengighetsgrupper (SCC-er)** over 25 moduler.

Codex (`codex/solid-26`, `35e8c16`) tok første målrettede steg ved å trekke lagret forslagslesing ut i `src/verrun/suggestion_records.py` og samle forslagsinstruksen i `suggest.prompt_for()`. Det reduserte lastede moduler for `metrics.stats()` fra **90 til 42** (−48 moduler) og krympet syklisk gruppe 4 fra 4 til 3 moduler (totalt **24 moduler** i 4 grupper).

| Måling | `d5152d6` (`main`) | `35e8c16` (`codex/solid-26`) | Etter Etappe 1 (`carbon/solid-etappe1-26`) |
| --- | ---: | ---: | ---: |
| Direkte sykliske grupper på modulnivå | 1 (`evidence` ↔ `evidence.junit`) | 1 | **0** |
| Sykliske grupper inkl. lokale importer | 4 (25 moduler) | 4 (24 moduler) | **1 (3 moduler)** |
| Vernede moduler i `rules.guarded_sources()` | 65 filer | 65 filer | **76 filer**, inkludert nye `kernel/`, `policy/`, `verification/`, `evidence/types.py` |
| `verrun.engine` og `verrun.cli_commands` i `policy_hash` | Utenfor | Utenfor | **Utenfor** |
| Kjøring av `validate_prompt_guide.py` på Python 3.9 | Krasjer med `TypeError` | Krasjer med `TypeError` | **Tydelig feilmelding + `exit 1`** |
| Variabelnavnet `open = True` i teknologiplugin | Blokkert av `SIDE_EFFECTS` | Blokkert av `SIDE_EFFECTS` | **Tillatt (AST sjekker kall og ubundne innebygde navn)** |
| `_helper_a.py` → `_helper_b.py` import | Blokkert (`helpers = ()`) | Blokkert (`helpers = ()`) | **Tillatt asyklisk (sirkel avvises før import)** |

Etter første etappe danner `suggest.py`, `views.py` og `workflow.py` fortsatt en sykel gjennom lokale importer. Integrasjonen deler formateringen av lagrede forslag. Oppslagene som trenger arbeidsflyten gjenstår.

**Ved oppgradering fra `d5152d6` endres godkjenningsgrunnlaget.** De nye filene inneholder regler som tidligere lå i vernede moduler. Gamle godkjenninger kan derfor ikke brukes videre uten ny kontroll. Se `verrun status --json` for hva den enkelte oppgaven trenger. En operatør skal aldri godkjenne på eierens vegne.

---

## 2. Før og etter: SOLID-arkitektur og 8 domenepakker

### 2.1 Før: Flat rot og 4 sirkulære klynger (`d5152d6`)

```mermaid
flowchart TD
    subgraph FLAT["Flat rot i src/verrun - 100 filer"]
        subgraph SCC1["SCC 1: Bevis - toppnivåsirkel"]
            EV["evidence/__init__.py"]
            JU["evidence/junit.py"]
            GO["evidence/go_json.py"]
            TR["evidence/trx.py"]
            EV <--> JU
            EV -.-> GO
            EV -.-> TR
            GO --> EV
            TR --> EV
        end

        subgraph SCC2["SCC 2: Kjerne og profiler - 13 moduler"]
            CO["core.py"]
            BP["build_profiles.py"]
            BE["build_execution.py"]
            PR["providers.py"]
            PA["provider_adapters/*"]
            LE["migrations / postgresql / class_evidence / openapi"]
            CO <--> BP
            BP <--> BE
            BE --> CO
            BP --> PR
            PR --> CO
            PR --> PA
            PA --> CO
            CO <--> LE
        end

        subgraph SCC3["SCC 3: Levering og regler - 4 moduler"]
            CM["commit.py"]
            DL["delivery.py"]
            RU["rules.py"]
            SR["source_requirements.py"]
            CM --> RU
            RU --> SR
            SR --> CM
            SR --> DL
            DL --> CM
        end

        subgraph SCC4["SCC 4: Arbeidsflyt og visning - 4 moduler"]
            ME["metrics.py"]
            SU["suggest.py"]
            VI["views.py"]
            WF["workflow.py"]
            ME <--> SU
            SU --> VI
            SU --> WF
            VI --> ME
            VI --> WF
            WF --> ME
            WF --> SU
        end
    end
```

### 2.2 Etter / Målarkitektur: 8 domenepakker i strengt lagdelt DAG

For å unngå navnekollisjoner i Python med eksisterende `src/verrun/providers.py` og `src/verrun/cli.py` organiseres de 8 domenepakkene rundt disse katalognavnene (alle eksisterende importer beholder bakoverkompatible re-eksporter):

| Lag | Domenepakke | Ansvar | I `policy_hash`? | Status i Etappe 1 |
| --- | --- | --- | --- | --- |
| **Lag 0** | `verrun.kernel/` | Rene stdlib-primitiver: feiltyper, hashing, atomisk FS, sikre stier, Git-miljø, konfigprimitiver. Bruker standardbiblioteket og egne moduler. | **Ja** (via lukke) | **Opprettet** (`errors`, `hashing`, `fs`, `git`, `config_primitives`) |
| **Lag 1** | `verrun.spi/` | Stabile `typing.Protocol`- og dataclass-kontrakter for teknologier, testbevis, tilbydere og kjøremiljø. | **Nei**. De delte bevisverdiene i `evidence/types.py` er vernet. | **Opprettet** (`technology`, `evidence`, `provider`, `execution`) |
| **Lag 2** | `verrun.policy/` | Rene godkjennings-, kandidat- og omfangsregler (sammen med `rules.py`, `intake.py`, `classification.py`). | **Ja** | **Opprettet** (`candidate.py` — bryter SCC 3) |
| **Lag 3a** | `verrun.verification/` + `verrun.evidence/` | Isolerte byggprofiler, kjøringspermits og strenge rapportlesere (`junit`, `go_json`, `trx`). | **Ja** | **Opprettet** (`isolated_profiles.py` + `evidence/types.py` — bryter SCC 1 og 2) |
| **Lag 3b** | `verrun.technologies/` | Data-baserte gjenkjennere og startmaler (`recognise`, `starter`, AST-kontroll, eksterne pakker). | Oppdagelse og utvalgte hjelpere | **Oppgradert** (`check_source` og asykliske `_helper`-importer) |
| **Lag 3c** | `verrun.provider_adapters/` (+ `providers.py`) | Transportadaptere for Codex, Claude, Gemini/Antigravity CLI og lokal OpenAI-kompatibel HTTP. | **Ja** (grenser) | **Avkoblet** fra `core.py` (importerer `verrun.kernel`) |
| **Lag 4** | `verrun.engine/` (+ `workflow_steps/`) | Stegorkestrering, forslagsgjenbruk, byggomprøving, rollevalg — **komposisjon i stedet for arv**. | **Nei** | **Opprettet** (`suggestion_lookup.py` — utenfor `guarded_sources()`) |
| **Lag 5** | `verrun.cli_commands/` (+ `task_views/`) | CLI-delkommandoer, køforhåndsvisning, operatørstatus, rapporter og lesekommandoer. | **Nei** | Eksisterer; avkobles videre i Etappe 2 |

```mermaid
flowchart TD
    subgraph L5["Lag 5: Grensesnitt - utenfor policy_hash"]
        CLI["cli_commands/ og main.py"]
        TV["task_views/ og views.py"]
    end

    subgraph L4["Lag 4: Orkestrering - utenfor policy_hash"]
        ENG["engine/ - suggestion_lookup m.fl."]
        WS["workflow_steps/ og workflow.py"]
    end

    subgraph L3["Lag 3: Utvidbare domeneadaptere"]
        VER["verification/ og evidence/types.py"]
        TECH["technologies/ - AST og plugins"]
        PA["provider_adapters/"]
    end

    subgraph L2["Lag 2: Vernet policy og regler"]
        POL["policy/candidate.py og rules.py"]
    end

    subgraph L1["Lag 1: Plugin- og motor-kontrakter"]
        SPI["spi/ - Protocol og dataclasses"]
    end

    subgraph L0["Lag 0: Ren stdlib-kjerne"]
        KER["kernel/ - 0 importer ut"]
    end

    CLI --> ENG
    TV --> ENG
    CLI --> TV
    ENG --> WS
    WS --> VER
    WS --> PA
    WS --> POL
    CLI --> TECH
    VER --> POL
    VER --> SPI
    TECH --> SPI
    PA --> SPI
    POL --> SPI
    POL --> KER
    VER --> KER
    PA --> KER
    SPI --> KER
```

### 2.3 Før og etter: `Workflow` (arv → komposisjon)

```mermaid
classDiagram
    class WorkflowBefore {
        <<Før - 5-veis multippel arv>>
    }
    note for WorkflowBefore "98 egne metoder + 95 arvede metoder · deler muterbar self.data direkte på tvers av 5 miksklasser"
    class ContextMixin
    class PlanMixin
    class VerificationMixin
    class ReviewMixin
    class ImplementationMixin

    ContextMixin <|-- WorkflowBefore
    PlanMixin <|-- WorkflowBefore
    VerificationMixin <|-- WorkflowBefore
    ReviewMixin <|-- WorkflowBefore
    ImplementationMixin <|-- WorkflowBefore

    class WorkflowAfter {
        <<Mål - tynn koordinator i engine/>>
        +state
        +roles
        +recheck
        +suggestions
        +reviews
    }
    note for WorkflowAfter "Én ren regel per beslutning · enkel å enhetsteste uten full oppgavetilstand"
    class ModelRolesService
    class BuildRecheckService
    class SuggestionLookupService
    class QueueReadinessService

    WorkflowAfter o-- ModelRolesService
    WorkflowAfter o-- BuildRecheckService
    WorkflowAfter o-- SuggestionLookupService
    WorkflowAfter o-- QueueReadinessService
```

### 2.4 Etappeplan

| Etappe | Innhold | Status |
| --- | --- | --- |
| **Etappe 1** | `kernel/`, `spi/`, `policy/candidate.py`, `verification/isolated_profiles.py`, `evidence/types.py`, `engine/suggestion_lookup.py`, oppgradert `technologies/__init__.py`, Python 3.11-vakt i `validate_prompt_guide.py`, `tests/test_architecture_invariants.py`, dette dokumentet | **Levert nå** |
| **Etappe 2** | Flytte oppslag ut av `suggest.matching_suggestion`, skille køregler fra innlesing, og la `report --stats` / `status --json` kjøre uten å importere hele `workflow.py` | Planlagt neste |
| **Etappe 3** | Flytte gjenværende `Workflow`-miksklasser til rene tjenester i `engine/`, offentlig plugin-kontrakttestpakke for eksterne bidragsytere, og valgfri forenkling av `policy_hash` for ubrukte policydokumenter | Senere |

---

## 3. Plugin-arkitektur for åpne GitHub-bidrag

Verrun skiller strengt mellom **dataforslag** (som er enkle og trygge å utvide) og **bevislesere** (som avgjør GREEN og alltid hører hjemme i den vernede motoren):

```mermaid
sequenceDiagram
    participant Dev as Bidragsyter på GitHub
    participant Ext as Teknologiplugin - innebygd eller pip-pakke
    participant AST as technologies.check_source
    participant PC as plugin_contract.validate
    participant Core as Verrun engine + policy_hash

    Dev->>Ext: Skriver én fil med recognise og ORDER
    Ext->>AST: Sjekkes før import ved innebygde moduler
    Note over AST: Tillater open = True og asykliske _helper-importer · avviser subprocess, importlib, open-kall og write_text-kall
    AST-->>Ext: Godkjent uten kjøring av prosjektkode
    Ext->>PC: Returnerer kun ren dict - kommandoer, bevis, språk
    PC-->>Core: Validerte dataforslag til verrun init
    Note over Core: Eksterne plugins får aldri kjøre kroker under GREEN · nye rapportlesere ligger i verrun/evidence/
```

### 3.1 Hvorfor AST-sjekken i `technologies/__init__.py` ble oppgradert

| Før (`SIDE_EFFECTS` navnesvarteliste) | Etter (scope-bevisst AST-sjekk) |
| --- | --- |
| `open = True` eller `def f(open=False)` ble avvist som «forbidden operation open» | Tillatt for entydige data og parametre. Tvetydig bruk avvises. |
| `system = "linux"` ble avvist | Et rent datafelt er tillatt. Kall og importerte operasjoner avvises. |
| `Path("x").write_text("x")` ble avvist | **Fortsatt avvist** før import |
| `open("x")`, `fn = open`, `Path("x").open()` ble avvist | **Fortsatt avvist** før import |
| `_helper_a.py` kunne ikke importere `_helper_b.py` (`helpers = ()`) | **Tillatt asyklisk**: private `_*.py`-hjelpere kan dele hjelpefunksjoner; importsirkler og import av offentlige gjenkjennere avvises før lasting |

### 3.2 Slik bidrar en ekstern utvikler med ny teknologistøtte

1. **Innebygd modul (1 fil i `src/verrun/technologies/<navn>.py`):**
   - Eksporter kun `__all__ = ["recognise"]`.
   - Sett et unikt heltall `ORDER`.
   - Definer `recognise(root, names, read, project, tracked)` (ingen standardverdier) som returnerer enten en forslags-`dict` validert av `plugin_contract.py`, en forklaringsstreng, eller `None`.
   - Bruk bare Python stdlib, `verrun.proposal_common` og eventuelle private `_*.py`-hjelpere i samme katalog.
   - Legg til en kontraktstest i `tests/` som beviser at `propose()` returnerer riktig forslag på et syntetisk tre.
2. **Ekstern pakke (for eksperimentelle teknologier):**
   - Registrer `recognise` i gruppen `verrun.technologies` i pakken. Installer en betrodd pakke utenfor prosjektet og velg den med `VERRUN_TECHNOLOGIES=distribusjon:navn`. Modulen kjører Python-kode ved lasting. AST-sjekken for innebygde moduler gir ingen sikkerhetsgaranti for eksterne pakker.
   - Merk at eksterne pakker kun foreslår oppsett i `init` — selve byggingen og testverifiseringen kjører alltid under brukerens eksplisitte godkjenning i Verruns vernede motor.

---

## 4. Tydelige, korte og stabile prompter, roller og policy-filer

Målet er at modellene bruker oppmerksomheten på **selve oppgaven** (`spec.md`, relevante kildefiler, testfunn og `AGENTS.md`) — ikke på lange, repeterende rolleinstrukser.

### 4.1 Generisk by default, overstyrbart per repo

| Lag | Plassering | Innhold | Når det endres |
| --- | --- | --- | --- |
| **1. Stabil rolleinstruks (standard)** | `src/verrun/defaults/agents/*.md` (`refiner`, `planner`, `test-writer`, `developer`, `architect`, `tester`, `code-reviewer`, `security-reviewer`) | Kort, tydelig, **teknologiuavhengig** kontrakt for rollen: hva som leveres, hva som ikke får røres og hvordan bevis oppgis | Sjelden (del av motorutgivelse) |
| **2. Repo-regler** | `AGENTS.md` i prosjektroten | Byggkommandoer, kodestil, feller, testregler og arkitekturkrav (`doctor` bør varsle dersom `AGENTS.md` blir lengre enn ~12 000 tegn) | Når prosjektets vaner endres |
| **3. Valgfri lokal rolleoverstyring** | `.verrun/agents/<rolle>.md` (konfigureres i `verrun init` / `verrun setup`) | Kun repo-spesifikke tillegg når standardrollen ikke er nok | Kun ved bevisst overstyring |
| **4. Oppgavekontekst** | `spec.md`, godkjent omfang, målrettet oppdagelse | Alt som gjelder *denne* oppgaven | Hver oppgave |

### 4.2 Unngå unødvendig `policy_hash`-ugyldiggjøring

I dag hashes policy-dokumenter og rollefiler bredt inn i hver godkjenning, også filer som ikke nødvendigvis brukes i den aktuelle pipelinens prompter (`PROJECT.md`, `WORKFLOW.md`, `policies/*.md`). **Anbefalt prinsipp videre:**

- Hashe **kun** prompt-maler, rollefiler og policy-filer som faktisk sendes til modellen (eller eksplisitt styrer godkjente portregler) for oppgavens pipeline.
- Behold endringer i visning, `doctor`, `status`, `queue` og `docs/` helt utenfor `policy_hash`.
- **Kjent avvik å rette i koordinert policy-vindu:** I Verruns eget repo sier `.verrun/agents/refiner.md` (linje 7) og `.verrun/WORKFLOW.md` (linje 7) `green`, mens `src/verrun/prompts/refine.txt` (linje 16) velger `preserve` for registrert refaktorering uten atferdsendring. Dette bør samkjøres i én kontrollert oppgradering med fake-provider-test som bekrefter at rene refaktoreringer velger `preserve`.

---

## 5. Enklest mulig oppstart og daglig arbeidsflyt

### 5.1 Den enkleste stien fra tomt repo til verifisert branch

```mermaid
flowchart LR
    INIT["1. verrun init"] --> SETUP["2. verrun setup"]
    SETUP --> NEW["3. verrun new beskrivelse --auto"]
    NEW --> GATE{"Menneskelig godkjenning"}
    GATE -->|Godkjenn omfang| RUN["Plan ved behov -> Tester -> Implementering -> GREEN -> Review"]
    RUN --> MERGE["4. git merge verrun/F001"]
    RUN -.->|M6 ved avbrutt kall| RESUME["verrun resume F001 i terminal"]
    RESUME --> RUN
```

Start med `verrun new "..." --auto`. Hvor mange ganger du må svare, avhenger blant annet av risiko, byggetillatelse og grensen for modellkall. Kontroller at oppgaven faktisk har levert en lokal gren før du fletter den. Ved levering som patch må du vurdere den lagrede diffen.

Fjernstyring i eksemplene forutsetter en økt med tilgang til riktig arbeidsmappe på Mac-en. Status kan leses uten å gi verktøyet tillatelse til å starte kjøringer.

### 5.2 Tre måter å styre Verrun på (Mac, Codex og `antigravity.google.com`)

```mermaid
flowchart TD
    subgraph MAC["1. Direkte på Mac - null ekstra verktøy"]
        M1["Terminal i repo"] --> M2["verrun init · setup · new --auto"]
        M2 --> M3["Godkjenn omfang og M6 direkte"]
    end

    subgraph CODEX["2. Fra Codex - desktop eller mobil/nett"]
        C1["Codex-økt i repo"] --> C2["verrun status --json · run-all --dry-run --json"]
        C2 --> C3["verrun new ... --auto"]
        C3 --> C4["Stopper trygt ved godkjenning og M6"]
    end

    subgraph AGY["3. Fra antigravity.google.com - mobil/nettleser"]
        A1["Antigravity Web / Remote Control"] --> A2["Agent i Mac-workspace"]
        A2 --> A3["Kjører verrun status / dry-run / new --auto"]
        A3 --> A4["Sender kort oppsummering og neste eierkommando"]
    end

    subgraph OPT["Valgfritt - aldri påkrevd"]
        O1["tmux · Tailscale · Agent of Empires"]
    end

    M2 --> V["Lokal Verrun-motor 0.4.0"]
    C3 --> V
    A3 --> V
    O1 -.->|Ved langvarige terminaløkter| V
```

| Styringsmåte | Når den passer best | Typiske kommandoer | Hva som krever menneske i terminal |
| --- | --- | --- | --- |
| **Mac-terminal** | Hverdagsutvikling, raske godkjenninger, M6 | `verrun init`, `verrun setup`, `verrun new "..." --auto`, `verrun resume <ID>` | Godkjenne omfang, M6 ved avbrutt kall, `git merge` |
| **Codex (Mac / mobil)** | Oppgavestyring, køforhåndsvisning, integrasjon | `verrun status --json`, `verrun run-all --dry-run --json`, `verrun report --stats` | Godkjenne endret policy, M6 (`verrun resume <ID>`), publisering |
| **`antigravity.google.com`** | Overvåke og starte arbeid fra mobil/nettleser mot Mac | Samme lesekommandoer og `--auto`-kjøring i Mac-workspace | Menneskelig bekreftelse ved M6 og endelig merge/push |
| **`tmux` / `Tailscale` / `Agent of Empires`** | **Valgfritt** hvis du vil ha vedvarende terminaløkter over SSH/VPN | Valgfri øktstyring rundt samme `verrun`-CLI | Ingen ekstra krav fra Verrun |

### 5.3 Sekvensdiagram: Hva skjer når du styrer en oppgave fra mobil via `antigravity.google.com` eller Codex?

```mermaid
sequenceDiagram
    participant U as Du - på mobil eller Mac
    participant A as Codex eller antigravity.google.com
    participant V as Verrun CLI på Mac
    participant G as Git-arbeidstre

    U->>A: "Fiks innloggingsbugg i F012 og vis status"
    A->>V: verrun status --json / run-all --dry-run --json
    V-->>A: Klar / blokkert med eksakt årsak og neste rolle
    A->>V: verrun resume F012 --auto (kun når tillatt og godkjent)
    V->>G: Kjører tester og bygger isolert kandidat
    alt Alt grønt og godkjent review
        V-->>A: COMPLETED med lokal branch verrun/F012
        A-->>U: "Klar til git merge verrun/F012"
    else M6 - avbrutt modellkall
        V-->>A: Stoppet - krever eierbekreftelse i interaktiv terminal
        A-->>U: "Kjør verrun resume F012 på Mac for å bekrefte videre kjøring"
    end
```

---

## 6. Kvalitetsporter og arkitekturinvarianter

`tests/test_architecture_invariants.py` verifiserer kontinuerlig at Etappe 1 ikke råtner:

1. Alle 8 domenepakkene (`kernel`, `spi`, `policy`, `verification`, `technologies`, `provider_adapters`, `engine`, `cli_commands`) finnes og lar seg importere.
2. **0 toppnivå-importsirkler** i hele `src/verrun/`.
3. **0 importsirkler (selv inkludert funksjonslokale importer)** i kjernelagene (`kernel`, `spi`, `policy`, `verification`, `evidence`, `technologies`, `provider_adapters`, `engine`, `core`, `providers`, `build_profiles`, `build_execution`, `commit`, `delivery`, `rules`, `source_requirements`, `metrics`).
4. `verrun.kernel` importerer ingenting utenfor `verrun.kernel`, og `verrun.spi` importerer bare fra `verrun.kernel` og `verrun.evidence.types`.
5. `verrun.engine` og `verrun.cli_commands` holdes **utenfor** `rules.guarded_sources()`, mens `kernel/`, `policy/candidate.py`, `verification/isolated_profiles.py` og `evidence/types.py` alltid er **innenfor**.
6. `validate_prompt_guide.check_python_version()` avviser Python < 3.11 med klar feilmelding før typeannotasjoner eller parsing kjører.
