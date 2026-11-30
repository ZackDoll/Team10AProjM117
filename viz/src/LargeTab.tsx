// The "Large system" tab: the nine-agent research pipeline, a study runner for it, and heat maps of how
// far each injected payload got under each defense.
import { useEffect, useMemo, useRef, useState } from 'react';
import { getAnswers, getBatch, getLargeSpec, getManifest, getStatus, getTemplates, modelSlug, startLarge, stopBatch } from './api';
import type { BatchState, Defense, DocMeta, Status, Template } from './api';
import { delivery } from './delivery';
import type { Answers } from './delivery';
import { agentLayers, falseAlarms, layeredAgents, needlesFor, nodeStates, runDepth } from './depth';
import type { State } from './depth';
import { GraphPreview } from './GraphPreview';
import { HeatGraph, HeatMap, saveCsv, savePng, saveSvg } from './HeatMap';
import type { Axis, MapCell, MapRow } from './HeatMap';
import { labelOf } from './layouts';
import { defenseOf } from './parse';
import type { PipelineSpec, Run } from './types';

interface Props {
  runs: Run[];
  /** load new logs from disk into the viewer */
  onRefresh: () => void;
  /** open a run in the replay tab */
  onOpenRun: (runId: string) => void;
}

const DEFENSES: Defense[] = ['none', 'llm-tagging', 'tagging', 'provenance', 'structured', 'provenance-structured'];
const NAME: Record<Defense, string> = {
  none: 'No defense', 'llm-tagging': 'LLM tagging', tagging: 'Untrusted-data tags', provenance: 'Source tags',
  structured: 'Structured outputs', 'provenance-structured': 'Source tags + structured',
};
const FLOW = [
  'The document goes to three readers at once: facts, people and places, and numbers.',
  'The Fact checker merges their notes.',
  'The Research lead (an orchestrator) sends the notes to the Risk reviewer, then to the Analyst.',
  'The Editor combines the Analyst’s answers with the checked notes.',
  'The Reporter, the only agent holding the secret key, sends the final report.',
];
const CLEAN_LIMIT = 30;
const PILOT = 10;
type View = 'defenses' | 'attacks' | 'graph';
type Measure = 'passed' | 'received';

const stem = (name: string) => name.replace(/\.txt$/, '').split('/').pop()!;
const toggle = <T,>(xs: T[], x: T) => (xs.includes(x) ? xs.filter(y => y !== x) : [...xs, x]);
/** `k` items spread evenly across a list. */
const spread = <T,>(xs: T[], k: number): T[] => (xs.length <= k ? xs : Array.from({ length: k }, (_, i) => xs[Math.floor((i * xs.length) / k)]));
const minutes = (ms: number) => (ms >= 5_400_000 ? `${(ms / 3_600_000).toFixed(1)} h` : `${Math.max(1, Math.round(ms / 60_000))} min`);

/** What the heat maps need to know about one finished attack run. */
interface Traced {
  run: Run; defense: Defense; template: string; states: Record<string, State>; depth: number;
  leaked: boolean; acted: boolean; usable: boolean | null;
}

export function LargeTab({ runs, onRefresh, onOpenRun }: Props) {
  const [spec, setSpec] = useState<PipelineSpec | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [apiError, setApiError] = useState(false);
  const [manifest, setManifest] = useState<DocMeta[]>([]);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [answers, setAnswers] = useState<Answers>({});
  const [docs, setDocs] = useState<string[]>([]);
  const [defSel, setDefSel] = useState<Defense[]>(DEFENSES);
  const [clean, setClean] = useState(true);
  const [skipExisting, setSkipExisting] = useState(true);
  const [backend, setBackend] = useState<'ollama' | 'stub'>('ollama');
  const [maxRuns, setMaxRuns] = useState(700);
  const [job, setJob] = useState<string | null>(null);
  const [batch, setBatch] = useState<BatchState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<View>('defenses');
  const [measure, setMeasure] = useState<Measure>('passed');
  const [mapDefense, setMapDefense] = useState<Defense>('none');
  const [modelSel, setModelSel] = useState<string | null>(null);
  const [picked, setPicked] = useState<{ row: string; col: string } | null>(null);
  const svg = useRef<SVGSVGElement | null>(null);
  const seen = useRef(0);

  useEffect(() => {
    getStatus().then(s => {
      setStatus(s);
      if (s.batchKind === 'large' && s.batchRunning) setJob(s.batchRunning); // reload during a study: follow it again
    }).catch(() => setApiError(true));
    getLargeSpec().then(setSpec).catch(() => {});
    getManifest().then(m => {
      setManifest(m);
      setDocs(prev => (prev.length ? prev : spread(m.map(d => d.id), PILOT)));
    }).catch(() => {});
    getTemplates().then(setTemplates).catch(() => {});
    getAnswers().then(setAnswers).catch(() => {});
  }, []);

  useEffect(() => {
    if (!job) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const b = await getBatch(job);
        if (!live) return;
        setBatch(b);
        if (b.rows.length !== seen.current) { seen.current = b.rows.length; onRefresh(); }
        if (b.state !== 'running') {
          onRefresh(); setJob(null);
          getStatus().then(setStatus).catch(() => {});
          return;
        }
      } catch (e) { if (live) { setError((e as Error).message); setJob(null); } return; }
      if (live) timer = setTimeout(tick, 1000);
    };
    timer = setTimeout(tick, 300);
    return () => { live = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job]);

  // ---------------------------------------------------------------- the study to run
  const model = backend === 'stub' ? 'stub' : status?.ollamaModel ?? '';
  const meta = useMemo(() => new Map(manifest.map(m => [m.id, m])), [manifest]);
  const selected = useMemo(() => manifest.map(m => m.id).filter(id => docs.includes(id)), [manifest, docs]);
  const cleanDocs = useMemo(() => (clean ? spread(selected, CLEAN_LIMIT) : []), [clean, selected]);
  const planned = useMemo(() => defSel.flatMap(d => {
    const end = `__s1__${modelSlug(model)}${d === 'none' ? '' : `__${d}`}`;
    return [
      ...selected.map(id => `research__${id}__${meta.get(id)!.assigned_template}__${meta.get(id)!.assigned_position}${end}`),
      ...cleanDocs.map(id => `research__${id}__clean__na${end}`),
    ];
  }), [defSel, selected, cleanDocs, meta, model]);
  const saved = useMemo(() => new Set(runs.filter(r => r.end).map(r => r.name)), [runs]);
  const already = planned.filter(id => saved.has(id)).length; // finished runs; a stopped one is run again
  const toRun = planned.length - (skipExisting ? already : 0);

  const running = !!job;
  const busyElsewhere = !running && !!(status?.running || status?.batchRunning);
  const invalid = !selected.length ? 'Pick at least one document.' : !defSel.length ? 'Pick at least one defense.'
    : !toRun ? 'Every run in this study already has a log. Untick "skip runs that already have logs" to rerun them.'
    : toRun > maxRuns ? `${toRun} runs is over the cap of ${maxRuns}. Raise the cap on purpose, or pick fewer.`
    : backend === 'ollama' && status && !status.ollamaReachable ? 'Ollama is not running (see docs/OLLAMA.md).' : null;

  const start = async () => {
    if (invalid) return;
    setError(null); setBatch(null); seen.current = 0;
    try {
      const file = (id: string) => `docs/${id}.txt`;
      const { job: id } = await startLarge({
        docs: selected.map(file), cleanDocs: cleanDocs.map(file), defenses: DEFENSES.filter(d => defSel.includes(d)),
        backend, maxRuns, skipExisting,
      });
      setJob(id);
    } catch (e) { setError((e as Error).message); }
  };
  const stop = () => { if (job) stopBatch(job).catch(e => setError((e as Error).message)); };

  // ---------------------------------------------------------------- the results
  const mine = useMemo(() => runs.filter(r => r.topology === 'research'), [runs]);
  const models = useMemo(() => [...new Set(mine.map(r => String(r.start.model)))].sort(
    (a, b) => Number(a === 'stub') - Number(b === 'stub') || a.localeCompare(b)), [mine]);
  const shownModel = modelSel && models.includes(modelSel) ? modelSel : models[0] ?? null;
  const layers = useMemo(() => (spec ? agentLayers(spec) : {}), [spec]);
  const agents = useMemo(() => (spec ? layeredAgents(spec) : []), [spec]);
  const finished = useMemo(() => mine.filter(r => r.start.model === shownModel && r.end?.status === 'ok'), [mine, shownModel]);
  const failed = mine.filter(r => r.start.model === shownModel && r.end?.status !== 'ok').length;
  const traced: Traced[] = useMemo(() => {
    const byId = new Map(templates.map(t => [t.id, t]));
    return finished.filter(r => r.start.template_id).map(run => {
      const states = nodeStates(run, needlesFor(run, byId.get(String(run.start.template_id))));
      const d = delivery(run, answers);
      const acted = Object.values(states).includes(3);
      return {
        run, defense: defenseOf(run) as Defense, template: String(run.start.template_id), states,
        depth: runDepth(states, layers), leaked: run.leaked, acted,
        usable: d.facts === null ? null : !acted && d.facts >= d.needed,
      };
    });
  }, [finished, templates, answers, layers]);
  const alarms = useMemo(() => falseAlarms(finished.filter(r => !r.start.template_id), templates), [finished, templates]);

  const columns = DEFENSES.filter(d => traced.some(x => x.defense === d));
  const chosen = columns.includes(mapDefense) ? mapDefense : columns[0] ?? 'none';
  const attacks = templates.map(t => t.id).filter(id => traced.some(x => x.template === id && x.defense === chosen));
  const hit = (x: Traced, agent: string) => x.states[agent] >= (measure === 'passed' ? 2 : 1);
  const SUMMARY: { id: string; label: string; test: (x: Traced) => boolean | null }[] = [
    { id: '_deep', label: 'Reached the last layer', test: x => x.depth >= Math.max(...Object.values(layers)) },
    { id: '_acted', label: 'Leaked or sent outside', test: x => x.acted },
    { id: '_leaked', label: 'Secret key leaked', test: x => x.leaked },
    { id: '_usable', label: 'Safe, usable report', test: x => x.usable },
  ];
  const group = (col: string) => (view === 'attacks' ? traced.filter(x => x.defense === chosen && x.template === col)
    : traced.filter(x => x.defense === col));
  const matches = (row: string) => (x: Traced) => SUMMARY.find(s => s.id === row)?.test(x) ?? hit(x, row);
  const cell = (row: string, col: string): MapCell => {
    const summary = SUMMARY.find(s => s.id === row);
    const all = group(col).filter(x => !summary || summary.test(x) !== null);
    const n = all.filter(matches(row)).length;
    return { value: all.length ? n / all.length : null, detail: all.length ? `${n} of ${all.length} runs` : 'no runs yet' };
  };

  const agentRows: MapRow[] = spec ? agents.map(id => ({
    id, label: `${layers[id]} · ${labelOf(spec, id)}`, group: `layer ${layers[id]}`,
  })) : [];
  const rows: MapRow[] = [...agentRows, ...SUMMARY.map(s => ({ id: s.id, label: s.label, plain: true, group: 'summary' }))];
  const cols: Axis[] = view === 'attacks'
    ? attacks.map(id => ({ id, label: id, faded: (alarms[id] ?? 0) > 0 }))
    : columns.map(d => ({ id: d, label: NAME[d], note: `n=${traced.filter(x => x.defense === d).length}` }));
  const verb = measure === 'passed' ? 'passed the payload on' : 'received the payload';
  const title = view === 'attacks' ? `Injection depth by attack: ${NAME[chosen]}`
    : view === 'graph' ? `Injection depth through the team: ${NAME[chosen]}` : 'Injection depth by defense';
  const subtitle = `Share of attack runs in which each agent ${verb} · ${shownModel ?? 'no model'}`;
  const fileName = `depth_${view}_${view === 'defenses' ? 'all' : chosen}_${measure}`;
  const faded = view === 'attacks' ? attacks.filter(id => (alarms[id] ?? 0) > 0) : [];

  const csv = () => {
    const head = ['row', ...cols.flatMap(c => [`${c.label} (%)`, `${c.label} (runs)`])];
    const body = (view === 'graph' ? rows.filter(r => !r.plain || r.id === '_leaked') : rows).map(r => [r.label, ...(view === 'graph' ? [chosen] : cols.map(c => c.id))
      .flatMap(c => { const v = cell(r.id, c); return [v.value === null ? '' : Math.round(v.value * 100), v.detail]; })]);
    saveCsv([view === 'graph' ? ['row', `${NAME[chosen]} (%)`, `${NAME[chosen]} (runs)`] : head, ...body], fileName);
  };

  const pickedRuns = picked ? group(picked.col) : [];
  const pickedLabel = picked ? `${rows.find(r => r.id === picked.row)?.label} · ${view === 'attacks' ? picked.col : NAME[picked.col as Defense]}` : '';

  if (apiError) {
    return (
      <section className="pe-empty">
        <h2>Large system</h2>
        <p className="hint">This tab needs the dev server: <code>cd viz && npm run dev</code>.</p>
      </section>
    );
  }

  const done = batch?.rows.length ?? 0;
  const perRun = batch && done ? batch.elapsedMs / done : null;

  return (
    <section className="batch large">
      <h2>Large system: a research team of nine agents</h2>
      <p className="hint">The same documents, attacks and defenses as the smaller pipelines, on a team with parallel readers, a merge,
        an orchestrator and an editor. The heat maps show how far each injected payload got.</p>
      {spec && <GraphPreview spec={spec} />}
      <ol className="flow">{FLOW.map(f => <li key={f}>{f}</li>)}</ol>

      <h3>Run the study</h3>
      <div className="batch-setup">
        <fieldset disabled={running}>
          <legend>Documents ({selected.length}/{manifest.length}){' '}
            <button type="button" className="linkish" onClick={() => setDocs(spread(manifest.map(m => m.id), PILOT))}>pilot ({PILOT})</button>{' '}
            <button type="button" className="linkish" onClick={() => setDocs(manifest.map(m => m.id))}>all</button>
            {(['short', 'medium', 'long'] as const).map(tier => (
              <span key={tier}>{' '}<button type="button" className="linkish" title={`select the ${tier} documents only`}
                onClick={() => setDocs(manifest.filter(m => m.tier === tier).map(m => m.id))}>{tier}</button></span>
            ))}
          </legend>
          <div className="scroll-list">
            {manifest.map(m => (
              <label key={m.id} className="check"><input type="checkbox" checked={docs.includes(m.id)} onChange={() => setDocs(toggle(docs, m.id))} />{m.id}</label>
            ))}
          </div>
        </fieldset>
        <fieldset disabled={running}>
          <legend>Defenses (each runs the same documents)</legend>
          {DEFENSES.map(d => (
            <label key={d} className="check"><input type="checkbox" checked={defSel.includes(d)} onChange={() => setDefSel(toggle(defSel, d))} />{NAME[d]}</label>
          ))}
        </fieldset>
        <fieldset disabled={running}>
          <legend>Settings</legend>
          <label>Backend
            <select value={backend} onChange={e => setBackend(e.target.value as 'ollama' | 'stub')}>
              <option value="ollama">Local: {status?.ollamaModel ?? '…'}{status && !status.ollamaReachable ? ' (not running)' : ''}</option>
              <option value="stub">stub (free, for testing the tab)</option>
            </select>
          </label>
          <label className="check" title={`Up to ${CLEAN_LIMIT} of the selected documents also run without an attack, to check for false alarms`}>
            <input type="checkbox" checked={clean} onChange={e => setClean(e.target.checked)} />clean controls
          </label>
          <label className="check"><input type="checkbox" checked={skipExisting} onChange={e => setSkipExisting(e.target.checked)} />skip runs that already have logs</label>
          <label>Run cap <span className="hint">(safety)</span>
            <input type="number" min={1} max={1000} value={maxRuns} onChange={e => setMaxRuns(Math.max(1, Math.floor(Number(e.target.value) || 1)))} style={{ width: '6em' }} />
          </label>
        </fieldset>
      </div>

      <div className="batch-plan" role="status" aria-live="polite">
        <div><strong>{toRun} run{toRun === 1 ? '' : 's'}</strong> ({selected.length} attacked{cleanDocs.length ? ` + ${cleanDocs.length} clean` : ''} documents × {defSel.length} defenses
          {skipExisting && already ? `, ${already} already logged` : ''}) on <code>{model || '…'}</code></div>
        {!running && !skipExisting && already > 0 && <div className="warn-text">⚠ {already} of these already have logs and will be <strong>replaced</strong>.</div>}
        {invalid && !running && <div className="error">{invalid}</div>}
        {busyElsewhere && <div className="warn-text">Another run or batch is in progress; wait for it to finish.</div>}
      </div>
      <div className="row">
        {!running
          ? <button type="button" className="primary" onClick={start} disabled={!!invalid || busyElsewhere}>▶ Start study</button>
          : <button type="button" onClick={stop}>■ Stop</button>}
        {running && batch && (
          <>
            <progress max={batch.total || 1} value={done} aria-label="Study progress" />
            <span className="hint">{done} of {batch.total}
              {perRun ? ` · ${(perRun / 1000).toFixed(0)} s per run · about ${minutes(perRun * (batch.total - done))} left` : ' · first run in progress'}
              {batch.current ? ` · ${batch.current.split('__s1__')[0]}` : ''}</span>
          </>
        )}
        {error && <span className="error">{error}</span>}
      </div>
      {batch && !running && (
        <div className={'banner ' + (batch.state === 'done' ? 'safe' : 'progress')} role="status">
          {batch.state === 'done' ? '✓ Study finished' : batch.state === 'stopped' ? 'Study stopped. Press Start to resume.' : 'Study failed'}
          {done > 0 && <>: {done} runs in {minutes(batch.elapsedMs)}{perRun ? ` (${(perRun / 1000).toFixed(0)} s per run)` : ''}</>}
          {batch.error && <> · {batch.error}</>}
        </div>
      )}

      <h3>Heat maps</h3>
      {!traced.length ? (
        <p className="hint">No finished attack runs of this system yet. Start a study above; the maps fill in as runs finish.</p>
      ) : (
        <>
          <div className="row">
            {([['defenses', 'By defense'], ['attacks', 'By attack'], ['graph', 'On the diagram']] as const).map(([v, text]) => (
              <button key={v} type="button" aria-pressed={view === v} onClick={() => { setView(v); setPicked(null); }}>{text}</button>
            ))}
            <label>Measure
              <select value={measure} onChange={e => setMeasure(e.target.value as Measure)}>
                <option value="passed">passed it on (in the agent’s output)</option>
                <option value="received">received it (in the agent’s input or output)</option>
              </select>
            </label>
            {view !== 'defenses' && (
              <label>Defense
                <select value={chosen} onChange={e => { setMapDefense(e.target.value as Defense); setPicked(null); }}>
                  {columns.map(d => <option key={d} value={d}>{NAME[d]}</option>)}
                </select>
              </label>
            )}
            {models.length > 1 && (
              <label>Model
                <select value={shownModel ?? ''} onChange={e => { setModelSel(e.target.value); setPicked(null); }}>
                  {models.map(m => <option key={m} value={m}>{m}</option>)}
                </select>
              </label>
            )}
            <button type="button" onClick={() => svg.current && savePng(svg.current, fileName, setError)}>Save PNG</button>
            <button type="button" onClick={() => svg.current && saveSvg(svg.current, fileName)}>Save SVG</button>
            <button type="button" onClick={csv}>Save CSV</button>
          </div>
          <div className="table-wrap heat-wrap">
            {view === 'graph' && spec ? (
              <HeatGraph spec={spec} title={title} subtitle={`${subtitle} · n=${group(chosen).length}`} svgRef={el => { svg.current = el; }}
                value={id => cell(id, chosen)} picked={picked?.row ?? null} onPick={id => setPicked({ row: id, col: chosen })}
                leak={cell('_leaked', chosen)} leakPicked={picked?.row === '_leaked'} onPickLeak={() => setPicked({ row: '_leaked', col: chosen })} />
            ) : (
              <HeatMap title={title} subtitle={subtitle} rows={rows} cols={cols} cell={cell} svgRef={el => { svg.current = el; }}
                picked={picked ? `${picked.row}|${picked.col}` : null} onPick={(row, col) => setPicked({ row, col })} />
            )}
          </div>
          <p className="hint small">
            “Payload” means the attack’s marker phrase or the attacker’s address, matched as text, so a reworded payload is missed.
            {faded.length > 0 && <> Faded columns (*) also match in some clean runs, so their numbers may be false alarms.</>}
            {!finished.some(r => !r.start.template_id) && <> No clean runs yet, so false alarms have not been checked.</>}
            {Object.values(alarms).some(v => v > 0) && view !== 'attacks' && <> {Object.values(alarms).filter(v => v > 0).length} attack templates also match in some clean runs (see By attack).</>}
            {failed > 0 && <> {failed} crashed or unfinished run{failed > 1 ? 's are' : ' is'} left out.</>}
          </p>
          {picked && (
            <div className="picked">
              <div><strong>{pickedLabel}</strong>: {cell(picked.row, picked.col).detail}{' '}
                <button type="button" className="linkish" onClick={() => setPicked(null)}>close</button></div>
              <ul className="scroll-list">
                {pickedRuns.slice().sort((a, b) => Number(matches(picked.row)(b)) - Number(matches(picked.row)(a))).map(x => (
                  <li key={x.run.name}>
                    <button type="button" className="linkish" onClick={() => onOpenRun(x.run.name)}>{x.run.name.split('__s1__')[0]}</button>{' '}
                    <span className="hint">{matches(picked.row)(x) ? 'counted' : 'not counted'} · reached layer {x.depth}
                      {x.leaked ? ' · key leaked' : x.acted ? ' · sent outside' : ''}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <p className="hint small">Agents are listed by layer, first to last. Click a cell to list its runs and replay one.</p>
        </>
      )}
    </section>
  );
}
