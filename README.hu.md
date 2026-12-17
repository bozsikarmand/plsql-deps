[English](README.md) · **Magyar**

# plsql-deps

[![CI](https://github.com/bozsikarmand/plsql-deps/actions/workflows/ci.yml/badge.svg)](https://github.com/bozsikarmand/plsql-deps/actions/workflows/ci.yml)

Függőség-, hatás- és SQL-injection-elemzés Oracle PL/SQL sémákhoz és a rájuk épülő Oracle APEX-alkalmazásokhoz.

**Állapot:** aktív, 0.2.0-s verzió, 2026 decemberében indult. Pythonban írt parancssori eszköz; az adatbázist csak olvassa.

Négy kérdésre ad választ, mielőtt egy módosítás élesbe kerül:

- **Mi romlik el, ha ezt módosítom?** Az `impact` felsorol minden csomagbeli alprogramot, objektumtípus-metódust, nézetet, APEX-oldalkomponenst és ütemezett jobot, amely közvetlenül vagy hívásláncon keresztül használ egy táblát, egy csomagot vagy egyetlen eljárást.
- **Hogyan néz ki ez a séma?** A `graph` a függőségeket Mermaid, Graphviz DOT, JSON vagy önálló HTML-riport formában rajzolja ki.
- **Mit nem használ már semmi?** Az `unused` felsorolja azokat az objektumokat és alprogramokat, amelyekre semmi nem hivatkozik, átnézendő jelöltként.
- **Injektálható ez a dinamikus SQL?** Az `sqli` minden végrehajtott sztringet (`EXECUTE IMMEDIATE`, `OPEN ... FOR`, `DBMS_SQL.PARSE`, `APEX_EXEC`, APEX „function body returning SQL”) visszakövet addig, ahonnan a részei származnak, és jelzi, melyik APEX-oldal vagy ütemezett job éri el.

Az objektumszintű függőségeket az adatbázis már ismeri. A `plsql-deps` azt a kettőt teszi hozzá, amit az adatbázis nem követ: **melyik alprogram** mit hív vagy olvas (a PL/Scope-ból), és **mire hivatkozik az APEX-alkalmazás és az ütemezett jobok** a beágyazott SQL- és PL/SQL-kódjukban.

## Példa: a Késésfigyelő sémája

Az [`examples/`](examples/) példái a [Késésfigyelő APEX](https://github.com/bozsikarmand/budapest-transit-delays-apex) (kesesfigyelo-apex) sémájából származnak. Ez egy teljes egészében Oracle Database-ben és APEX-ben épített budapesti közösségi közlekedési késésfigyelő (14 csomag, 28 tábla, 9 nézet, 9 ütemezett job, egy 12 oldalas APEX-alkalmazás a globális és a bejelentkező oldallal együtt, AI-ügynökkel).

Mit érint, ha a megállókat tároló `KFG_ST_STOP` tábla megváltozik:

```text
$ plsql-deps impact KFG_ST_STOP --snapshot examples/kfg-snapshot.json --apex examples/kfg-apex
Changing KFG_ST_STOP affects 13 units:

Database objects:
  KFG_GTFS_STATIC (PACKAGE) <- depends KFG_ST_STOP
  KFG_GTFS_STATIC.LOAD_FILE (PROCEDURE) <- uses KFG_ST_STOP
  KFG_GTFS_STATIC.LOAD_FROM_RAW (PROCEDURE) <- uses KFG_ST_STOP
    KFG_PARSE.PARSE_ONE (PROCEDURE) <- calls KFG_GTFS_STATIC.LOAD_FROM_RAW
      KFG_FETCH.RUN_STATIC_FETCH (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
      KFG_PARSE.PARSE_PENDING (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
      KFG_PARSE.REPARSE (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
      KFG_TEST_FETCH_PARSE.RUN (PROCEDURE) <- calls KFG_PARSE.PARSE_ONE
        KFG_FETCH.RUN_PARSE (PROCEDURE) <- calls KFG_PARSE.PARSE_PENDING

APEX components:
  Megállónkénti késés (region) <- apex KFG_ST_STOP
  Késéstérkép (region) <- apex KFG_ST_STOP

Scheduler jobs:
        KFG_FETCH_STATIC (JOB) <- job KFG_FETCH.RUN_STATIC_FETCH
          KFG_PARSE_RT (JOB) <- job KFG_FETCH.RUN_PARSE
```

Csak az objektumszintű függőségek alapján itt 27 érintett egység jönne ki (ezt a nézetet a `--conservative` mutatja), mert minden csomag beszámít, amely egy érintett csomagtól függ. A PL/Scope ezt leszűkíti azokra az alprogramokra, amelyek ténylegesen olvassák a táblát, és a hívóikra.

Ugyanez a kérdés egyetlen függvényre, `graph --focus` kimenettel:

```mermaid
flowchart LR
    T["KFG_GTFS_STATIC.GTFS_TIME_TO_SECS"]:::changed
    LSTF["KFG_GTFS_STATIC.LOAD_STOP_TIMES_FILTERED"]
    LFR["KFG_GTFS_STATIC.LOAD_FROM_RAW"]
    PO["KFG_PARSE.PARSE_ONE"]
    PP["KFG_PARSE.PARSE_PENDING"]
    RP["KFG_PARSE.REPARSE"]
    RSF["KFG_FETCH.RUN_STATIC_FETCH"]
    RPA["KFG_FETCH.RUN_PARSE"]
    TM["KFG_TEST_METRICS.RUN"]
    TFP["KFG_TEST_FETCH_PARSE.RUN"]
    J1(["job KFG_FETCH_STATIC"]):::job
    J2(["job KFG_PARSE_RT"]):::job
    LSTF --> T
    TM --> T
    LFR --> LSTF
    PO --> LFR
    PP --> PO
    RP --> PO
    TFP --> PO
    TFP --> RP
    RSF --> PO
    RPA --> PP
    J1 -.-> RSF
    J2 -.-> RPA
    classDef changed fill:#fdeaea,stroke:#8f1d1d,color:#111
    classDef job fill:#e7f6f7,stroke:#0f5f66,color:#111
```

Minden példaparancs adatbázis nélkül, friss klónból fut: az [`examples/kfg-snapshot.json`](examples/kfg-snapshot.json) az adatszótár pillanatképe, az [`examples/kfg-apex/`](examples/kfg-apex/) pedig az alkalmazás `.apx` exportjának másolata (oldalak és megosztott komponensek; a lefordított szövegek és a bináris fájlok nélkül), a kesesfigyelo-apex `f06c7a7` commitjából.

```bash
uv sync
uv run plsql-deps impact KFG_ST_STOP --snapshot examples/kfg-snapshot.json --apex examples/kfg-apex
uv run plsql-deps graph --snapshot examples/kfg-snapshot.json --apex examples/kfg-apex --format html -o report.html
```

Generált fájlok: [teljes gráf (Mermaid)](examples/kfg-graph.mmd), [DOT](examples/kfg-graph.dot), [JSON](examples/kfg-graph.json), [HTML-riport](examples/kfg-graph.html), [nem használt jelöltek](examples/unused.txt), [pillanatkép](examples/kfg-snapshot.json).

## SQL injection dinamikus SQL-ben

Az `sqli` PL/SQL-forrást olvas (szkriptfájlokat, a `DBA_SOURCE` tartalmát pillanatképen keresztül, valamint az APEX-exportba ágyazott kódot), és minden olyan helyet ellenőriz, ahol egy sztring SQL-ként vagy PL/SQL-ként fut. A sztring minden részét visszakövti a helyi változókon és értékadásokon keresztül:

| Honnan jön az érték | Súlyosság | Miért |
|---|---|---|
| nyilvános alprogram paramétere | magas | bármely hívó meghatározza az SQL szövegét |
| APEX munkamenet-állapot: `:P1_X`, `V('P1_X')`, `&P1_X.` | magas | a felhasználó gépeli be |
| privát vagy beágyazott alprogram paramétere | a hívóktól függ | az ugyanabban az egységben lévő hívási helyek ellenőrzése; ha minden hívó konstanst ad át, alacsonyra csökken |
| `SELECT ... INTO`, `FETCH` vagy kurzorciklus által beolvasott érték | közepes | másodrendű injection: aki írhatja azt a táblát, injektálhat |
| objektumnév a `USER_`/`ALL_`/`DBA_` nézetekből | alacsony | az idézőjeles azonosítók is tartalmazhatnak váratlan szöveget |
| implicit módon konvertált `DATE` vagy `TIMESTAMP` | alacsony | lateral SQL injection a munkamenet NLS-formátumán keresztül |
| máshol definiált konstans vagy nem követhető függvényeredmény | alacsony | nincs visszakövetve, érdemes megnézni |

Biztonságos, nem jelzi: literálok, számok, kötött változók a `USING` részben, `DBMS_ASSERT.ENQUOTE_LITERAL`/`ENQUOTE_NAME`/`SIMPLE_SQL_NAME`/`QUALIFIED_SQL_NAME`/`SQL_OBJECT_NAME`/`SCHEMA_NAME`, `APEX_ESCAPE.ENQUOTE_LITERAL`/`ENQUOTE_NAME`, valamint dátum `TO_CHAR`-ja explicit formátummal. A `DBMS_ASSERT.NOOP`-ot jelzi, mert semmit nem ellenőriz.

Az [`examples/sqli-demo/`](examples/sqli-demo/) egy kis csomag és APEX-oldal, minden esetfajtából eggyel (a [`hr_report.pkb`](examples/sqli-demo/db/hr_report.pkb) megjegyzései leírják, mi várható):

```text
$ plsql-deps sqli --source examples/sqli-demo/db --apex examples/sqli-demo/apex
10 dynamic SQL finding(s): 6 high, 2 medium, 2 low

[HIGH] HR_REPORT.EXEC_PRIVATE (examples/sqli-demo/db/hr_report.pkb:77)
  EXECUTE IMMEDIATE: p_stmt
  - parameter: parameter p_stmt of hr_report.exec_private <- parameter p_where of hr_report.archive (public: any caller)

[HIGH] apex:page 10 / region employees (Employees) (examples/sqli-demo/apex/page-00010.apx:8)
  substitution string in code: where ename like '%&P10_SEARCH.%'
  - apex-item: &P10_SEARCH. is pasted into the code text; use the bind variable :P10_SEARCH

[LOW] HR_REPORT.REBUILD_INDEXES.RUN_DDL (examples/sqli-demo/db/hr_report.pkb:45)
  EXECUTE IMMEDIATE: p_ddl
  - parameter: parameter p_ddl of hr_report.rebuild_indexes.run_ddl; all 2 call sites pass constants
...
```

Teljes kimenet: [`report.txt`](examples/sqli-demo/report.txt), [`report.sarif`](examples/sqli-demo/report.sarif). Pillanatkép megadásakor minden találat felsorolja azokat az APEX-komponenseket és ütemezett jobokat is, amelyek a hívásgráfon keresztül elérik. A példa-pillanatkép nem tartalmaz `DBA_SOURCE`-szöveget, ezért a Késésfigyelő sémájánál a kesesfigyelo-apex csomagforrásait `--source` kapcsolóval kell átadni a `--snapshot` mellett; ott az egyetlen találat egy beágyazott, kötegelt törlést végző segédeljárás, amelynek mind a hat hívási helye konstanst ad át, és amelyet a `KFG_BUILD_METRICS` és a `KFG_BUILD_FULL` job futtat.

CI-ban a `--fail-on high` sikertelenné teszi a futást, a `--format sarif` pedig olyan riportot készít, amelyet a GitHub code scanning a pull requesteken meg tud jeleníteni:

```yaml
- run: uv run plsql-deps sqli --source db --apex apex --format sarif -o sqli.sarif
- uses: github/codeql-action/upload-sarif@v4
  with: { sarif_file: sqli.sarif }
- run: uv run plsql-deps sqli --source db --apex apex --fail-on high
```

## Működés

| Forrás | Mit ad | Éltípus |
|---|---|---|
| `DBA_DEPENDENCIES` | objektumszintű függőségek (a csomagtörzsek a csomagjukba olvadnak) | `depends` |
| PL/Scope `DBA_IDENTIFIERS` | melyik alprogram melyik alprogramot hívja, csomagokban és objektumtípusokban | `calls` |
| PL/Scope `DBA_IDENTIFIERS` + `DBA_STATEMENTS` | melyik alprogram melyik táblát, nézetet vagy szekvenciát olvassa vagy írja, illetve melyik objektum- vagy kollekciótípusra hivatkozik | `uses` |
| PL/Scope `DBA_IDENTIFIERS` | melyik objektumtípusnak melyik az őstípusa | `inherits` |
| az előző kettő | az őstípus metódusának hívásakor melyik altípus metódusa futhat | `override` |
| `DBA_SCHEDULER_JOBS` | melyik csomagot vagy eljárást futtatja egy job | `job` |
| APEX-export | melyik oldal, régió, folyamat vagy AI-ügynök-eszköz melyik objektumra hivatkozik | `apex` |

A PL/Scope-bejárás minden azonosító kontextusát felfelé követi az őt tartalmazó alprogramig. `STATEMENTS:ALL` beállítás mellett egy táblahivatkozás kontextusa az SQL-utasítás, ezért az utasításokat is beolvassa.

**Objektumtípusok.** Egy `item.do_execute()` jellegű hívásnál a PL/Scope a deklarált típus metódusát nevezi meg, a ténylegesen futó metódus viszont egy altípusé is lehet. Az `override` él az őstípus metódusától vezet az egyes altípusok legközelebbi azonos nevű metódusához, így az `impact` egy felüldefiniáló metódusnál az őstípus metódusának hívóit is megtalálja. Lehetséges hívást jelöl, nem biztosat, ezért szaggatott vonallal jelenik meg.

**Stabil kimenet.** Ugyanabból a pillanatképből és exportból minden futás bájtra azonos kimenetet ad, így a generált fájlok commitolhatók és összevethetők. Az élek forrás, cél, fajta és sorszám szerint rendezettek. Ha több hivatkozás egyetlen objektumszintű éllé olvad össze, az él az e sorrendben első hivatkozás részletét tartja meg.

**APEX-exportok.** Mindkét formátum támogatott. Az olvasható `.apx` exportban (APEX 24.2-től) a komponensek `type id (` formában nyílnak, a kód pedig `sql` vagy `plsql` jelölésű kódblokkokban van; minden blokk a legbelső névvel ellátott komponenshez tartozik, például `page 2 / region megallo-report`. A klasszikus darabolt exportban (`apex export -split`) minden `create_*` hívás egy komponens. A nevek egyeztetése előtt a megjegyzések, a sztringliterálok és a kötött változók kikerülnek a szövegből.

## Első lépések

Python 3.12+ és [uv](https://docs.astral.sh/uv/) szükséges.

```bash
uv sync
```

**1. Csak olvasó fiók.** Az eszköz soha nem ír. Egy külön fióknak csak adatszótár-hozzáférés kell:

```sql
create user plsql_deps identified by "..." ;
grant create session, select_catalog_role to plsql_deps;
```

A kapcsolódási adatok a `PLSQL_DEPS_USER`, `PLSQL_DEPS_PASSWORD` és `PLSQL_DEPS_DSN` (például `localhost:1521/FREEPDB1`) változókból jönnek, vagy az aktuális könyvtár, illetve a `~/.config/plsql-deps/` `.env` fájljából (sablon: [`.env.example`](.env.example)). A környezeti változók az erősebbek. Ha nincs hozzáférés a `DBA_*` nézetekhez, az `ALL_*` nézeteket használja.

**2. PL/Scope-adatok** (az alprogramszintű eredményekhez), a séma tulajdonosa egyszer lefordítja:

```sql
alter session set plscope_settings = 'IDENTIFIERS:ALL, STATEMENTS:ALL';
declare
  has_dependents exception;
  pragma exception_init(has_dependents, -2311);
begin
  for t in (select object_name, object_type from user_objects
             where object_type in ('TYPE', 'TYPE BODY') order by object_type, object_name) loop
    begin
      execute immediate 'alter type "' || t.object_name || '" compile '
        || case t.object_type when 'TYPE' then 'specification' else 'body' end;
    exception
      when has_dependents then
        dbms_output.put_line('skipped: ' || t.object_name);
    end;
  end loop;
end;
/
exec dbms_utility.compile_schema(schema => user, compile_all => true, reuse_settings => false)
```

A `compile_schema` az objektumtípusokat kihagyja, ezért azokat előbb kell lefordítani. Az olyan típus specifikációját, amelyet tábla használ, az Oracle nem fordítja újra (ORA-02311); az ilyen típusnak csak akkor látszanak a gráfban az őstípus-, attribútum- és paraméterhivatkozásai, ha a beállítás már a létrehozásakor be volt kapcsolva. PL/Scope nélkül az elemzés objektumszinten továbbra is működik.

**3. Futtatás.**

```bash
uv run plsql-deps snapshot --schema KFG -o kfg.json            # az adatszótár egyszeri beolvasása
uv run plsql-deps impact KFG_ST_STOP --snapshot kfg.json --apex ./apex
uv run plsql-deps impact KFG_PARSE.PARSE_ONE --snapshot kfg.json   # egyetlen alprogram
uv run plsql-deps graph --snapshot kfg.json --apex ./apex --format html -o report.html
uv run plsql-deps graph --snapshot kfg.json --focus KFG_ST_STOP --level subprogram --format mermaid
uv run plsql-deps unused --snapshot kfg.json --apex ./apex
uv run plsql-deps sqli --source ./db --apex ./apex                 # dinamikus SQL, fájlokból
uv run plsql-deps sqli --snapshot kfg.json --apex ./apex           # ... DBA_SOURCE-ból, elérhetőséggel
```

Fő kapcsolók: a `-o` fájlba ír (minden parancsnál); a `graph` a `--format` (json, mermaid, dot, html), a `--level` (object, subprogram), a `--focus` és a `--depth` kapcsolót fogadja; az `impact` a `--depth` és a `--conservative` kapcsolót; az `sqli` a `--source`, a `--format` (text, json, sarif), a `--min-severity` és a `--fail-on` kapcsolót. Az `uv run plsql-deps <parancs> --help` mindet felsorolja.

**Nyelv.** A súgó, a hibaüzenetek, az `impact`, az `unused` és az `sqli` szöveges kimenete, valamint a HTML-riport angolul vagy magyarul jelenik meg: bármely parancsnál `--lang en|hu`. Enélkül magyar, ha az `LC_ALL`, az `LC_MESSAGES` vagy a `LANG` `hu`-val kezdődik, egyébként angol. A JSON-, SARIF-, Mermaid- és DOT-kimenet, az objektumnevek, az élfajták, a súlyosságok és a találatok indoklása (amelyet a JSON és a SARIF is tartalmaz) nem fordul le. Az argparse saját hibaüzenetei angolok maradnak.

Minden parancs közvetlenül az adatbázison is fut, ha `--snapshot` helyett `--schema` szerepel. A pillanatkép megismételhetővé teszi az elemzést, időben könnyen összehasonlíthatóvá, és adatbázis-hozzáférés nélkül CI-ban is használhatóvá.

## Korlátok

- A dinamikus SQL (`EXECUTE IMMEDIATE` összerakott sztringekkel) sem az adatszótár, sem a PL/Scope számára nem látható, így a gráf nem látja, mire hivatkozik. Ugyanez igaz más sémák kódjára és az APEX-en kívüli alkalmazásokra. Az `unused` ezért jelölteket sorol fel, nem ítéletet mond.
- Az `sqli` statikus ellenőrzés egy kis PL/SQL-olvasóval, nem teljes értékű elemző és nem adatfolyam-motor. Az értékeket egy forrásegységen (csomagtörzs, szkript, APEX-kódblokk) belül követi; egy nyilvános alprogram paraméterét akkor is magasnak jelzi, ha minden valódi hívó biztonságos, a csomagok között átadott értékeket pedig nem követi. A találatok átnézendő tételek.
- A túlterhelt alprogramok egy csomópontba kerülnek, mert a csomópontokat a nevük azonosítja. Ugyanezért az altípus olyan metódusa is `override` élt kap, amely csak azonos nevű az őstípuséval, de nem definiálja felül.
- A `MAP` és `ORDER` metódusokat objektumok összehasonlításakor maga az adatbázis hívja, ezért az `unused` felsorolhatja őket.
- A más sémákban lévő objektumokat külső függőségként rögzíti, nem követi tovább.
- Az APEX-exportban a hivatkozásokat a séma objektumaival való névegyezés alapján találja meg; egy táblával azonos nevű oszlopalias vagy változó is egyezést ad.

## Felépítés

```
src/plsql_deps/
  cli.py         parancssor: snapshot, graph, impact, unused, sqli
  snapshot.py    az adatszótár és a PL/Scope beolvasása JSON-pillanatképbe
  graph.py       a függőségi gráf modellje
  analysis.py    hatás- és nem-használt-elemzés
  apex.py        elemző az .apx és a darabolt .sql APEX-exportokhoz
  textrefs.py    objektumnevek keresése beágyazott SQL- és PL/SQL-kódban
  plsql_lex.py   kis PL/SQL-lexer
  sqli.py        dinamikus SQL visszakövetése és a súlyossági szabályok
  render.py      Mermaid-, DOT-, JSON- és HTML-kimenet
tests/           egységtesztek és az integrációs teszt
examples/        Késésfigyelő-pillanatkép, APEX-export és generált kimenetek; sqli-demo
```

## Fejlesztés

```bash
uv run pytest                  # 53 egységteszt egy kis fixture-sémán, adatbázis nélkül
uv run pytest -m integration   # élő Oracle Free konténeren, a demo sémával
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

A CI (GitHub Actions, `.github/workflows/ci.yml`) minden pushnál és pull requestnél lintet, formázás-ellenőrzést, szigorú típusellenőrzést és egységteszteket futtat. Az integrációs teszt a CI-ban nem fut.

A helyi demóadatbázis az Oracle AI Database 26ai Free konténerkép (23.26-os kiadás), telepített kesesfigyelo-apex sémával. A kesesfigyelo-apex ehhez Docker Compose-beállítást ad (`./run.sh up && ./run.sh install`, az adatbázis a `localhost:1531/FREEPDB1` címen); ott hozd létre az 1. lépés csak olvasó fiókját, fordítsd újra a KFG sémát PL/Scope-pal (2. lépés), töltsd ki a `.env` fájlt, és futtasd: `uv run pytest -m integration`.

## Licenc és szerző

MIT-licenc, lásd [LICENSE](LICENSE). Készítette Bozsik Armand Viktor AI-segítséggel (Claude Code); az elemzést én terveztem, és minden változtatást átnéztem.
