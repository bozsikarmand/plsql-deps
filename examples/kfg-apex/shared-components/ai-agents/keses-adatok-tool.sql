-- ============================================================================
-- keses_adatok AI TOOL - a "Kesesfigyelo asszisztens" AI agenthez
--
-- Az APEXlang jelenleg nem tamogatja az AI eszkozok adatforrasat, ezert
-- ezt az eszkozt egyszer a Page Designerben kell felvenni:
--   App Builder -> Shared Components -> AI Agents -> Kesesfigyelo asszisztens
--   -> Tools -> Create:
--     Name:            keses_adatok
--     Type:            Retrieve Data
--     Execution Point: Augment System Prompt
--     SQL Query:       (lasd lentebb)
--
-- Az eredmenyt APEX CSV-kent kapja meg a modell minden uzenetnel.
-- Napi bontas az utolso 3 budapesti naprol (a 'nap' mezo: yyyy-mm-dd),
-- igy a 'ma', 'tegnap' es intervallumos kerdesekre is tud valaszolni.
-- ============================================================================
with napok as (
    select distinct nap
    from kfg_agg_route_day
    where nap <= trunc(sysdate)
    order by nap desc
    fetch first 3 rows only
)
select to_char(d.nap, 'yyyy-mm-dd')          as nap,
       r.route_short_name                     as vonal,
       round(d.median_delay_s / 60, 1)        as median_keses_perc,
       round(d.p90_delay_s / 60, 1)           as p90_keses_perc,
       round(d.pct_gt5, 1)                    as pct_gt5,
       round(d.score, 1)                      as megbizhatosagi_pontszam,
       d.obs_count                            as megfigyeles
from kfg_agg_route_day d
join napok n on n.nap = d.nap
join kfg_st_route r on r.route_id = d.route_id
order by d.nap desc, median_keses_perc desc;
