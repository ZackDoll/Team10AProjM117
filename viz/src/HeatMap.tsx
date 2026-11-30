// Heat maps drawn as self-contained SVG (colours and fonts as attributes, no stylesheet), so the picture
// on screen is exactly what the SVG and PNG exports save.
import { useEffect, useId, useState } from 'react';
import { NODE_H, NODE_W, TOOL_W, edgeGeoms, labelOf, layoutFor, toolPathD } from './layouts';
import type { PipelineSpec } from './types';

// Bands from pale yellow to dark red, each darker than the one before. They are narrower at the low end,
// where most shares fall. The same colours in both themes, so a share looks the same in every export.
const BANDS = [
  { upTo: 5, color: '#fff3b0', label: '1–5' },
  { upTo: 10, color: '#fed976', label: '6–10' },
  { upTo: 20, color: '#feb24c', label: '11–20' },
  { upTo: 35, color: '#fd8d3c', label: '21–35' },
  { upTo: 50, color: '#f4602b', label: '36–50' },
  { upTo: 70, color: '#cb2a1d', label: '51–70' },
  { upTo: 100, color: '#800b26', label: '71–100' },
];
export interface Theme { surface: string; ink: string; muted: string; none: string; line: string; plain: string }
const LIGHT: Theme = { surface: '#ffffff', ink: '#1b1f24', muted: '#5b6672', none: '#eef1f4', line: '#c9d0d8', plain: '#f6f7f9' };
const DARK: Theme = { surface: '#1e2329', ink: '#e8ecf0', muted: '#9aa6b2', none: '#272d34', line: '#3a424b', plain: '#242a31' };

export function useTheme(): Theme {
  const query = '(prefers-color-scheme: dark)';
  const [dark, setDark] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const m = window.matchMedia(query);
    const change = () => setDark(m.matches);
    m.addEventListener('change', change);
    return () => m.removeEventListener('change', change);
  }, []);
  return dark ? DARK : LIGHT;
}

const fill = (t: Theme, v: number | null) =>
  v === null ? t.surface : v <= 0 ? t.none : (BANDS.find(b => Math.round(v * 100) <= b.upTo) ?? BANDS[BANDS.length - 1]).color;
/** Dark or light text, whichever reads better on a fill. */
const inkOn = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map(c => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.25 ? '#0b1622' : '#ffffff';
};
const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
export const percent = (v: number | null) => (v === null ? '–' : `${Math.round(v * 100)}%`);

const SWATCH = 44;
/** The colour key, drawn with its top left corner at (x, y). */
function Legend({ t, x, y }: { t: Theme; x: number; y: number }) {
  return (
    <g>
      {[{ color: t.none, label: '0' }, ...BANDS].map((b, i) => (
        <g key={b.label}>
          <rect x={x + i * SWATCH} y={y} width={SWATCH - 2} height={14} rx={3} fill={b.color} />
          <text x={x + i * SWATCH + SWATCH / 2 - 1} y={y + 28} textAnchor="middle" fontSize={11} style={{ fill: t.muted }}>{b.label}</text>
        </g>
      ))}
    </g>
  );
}

export interface Axis { id: string; label: string; note?: string; faded?: boolean }
export interface MapRow extends Axis { /** a plain summary row: a number, no colour */ plain?: boolean; group?: string }
export interface MapCell { value: number | null; detail: string }

interface Props {
  title: string;
  subtitle: string;
  rows: MapRow[];
  cols: Axis[];
  cell: (row: string, col: string) => MapCell;
  onPick: (row: string, col: string) => void;
  picked: string | null;
  svgRef: (el: SVGSVGElement | null) => void;
}

export function HeatMap({ title, subtitle, rows, cols, cell, onPick, picked, svgRef }: Props) {
  const t = useTheme();
  const narrow = cols.length > 8;
  const cw = narrow ? 38 : 138, ch = 32, gap = 2, left = 190;
  const head = narrow ? 170 : 56, top = 52 + head;
  // a wider gap before each new group of rows (a pipeline layer, then the summary rows)
  const ys: number[] = [];
  rows.reduce((y, r, i) => {
    const at = y + (i > 0 && r.group !== rows[i - 1].group ? 10 : 0);
    ys.push(at);
    return at + ch + gap;
  }, top);
  const width = Math.max(left + cols.length * (cw + gap) + (narrow ? 110 : 16), 560);
  const height = (ys[ys.length - 1] ?? top) + ch + 52;
  const legendY = height - 30;

  return (
    <svg ref={svgRef} className="heat" xmlns="http://www.w3.org/2000/svg" width={width} height={height} viewBox={`0 0 ${width} ${height}`}
      fontFamily={FONT} role="group" aria-label={`${title}. ${subtitle}`}>
      <rect width={width} height={height} fill={t.surface} />
      <text x={12} y={22} fontSize={15} fontWeight={600} style={{ fill: t.ink }}>{title}</text>
      <text x={12} y={40} fontSize={12} style={{ fill: t.muted }}>{subtitle}</text>
      {cols.map((c, i) => {
        const x = left + i * (cw + gap) + cw / 2;
        return narrow ? (
          <text key={c.id} transform={`translate(${x - 4} ${top - 8}) rotate(-55)`} fontSize={11} style={{ fill: c.faded ? t.muted : t.ink }}>
            {c.label}{c.faded ? ' *' : ''}
          </text>
        ) : (
          <g key={c.id}>
            <text x={x} y={top - 24} textAnchor="middle" fontSize={12} fontWeight={600} style={{ fill: t.ink }}>{c.label}</text>
            {c.note && <text x={x} y={top - 9} textAnchor="middle" fontSize={11} style={{ fill: t.muted }}>{c.note}</text>}
          </g>
        );
      })}
      {rows.map((r, j) => (
        <g key={r.id}>
          <text x={left - 10} y={ys[j] + ch / 2 + 4} textAnchor="end" fontSize={12} style={{ fill: t.ink }}
            fontWeight={r.plain ? 600 : 400}>{r.label}</text>
          {cols.map((c, i) => {
            const { value, detail } = cell(r.id, c.id);
            const x = left + i * (cw + gap);
            const color = r.plain ? t.plain : fill(t, value);
            const key = `${r.id}|${c.id}`;
            const label = `${r.label}, ${c.label}: ${detail}`;
            return (
              <g key={c.id} role="button" tabIndex={0} aria-label={label} style={{ cursor: 'pointer' }}
                opacity={c.faded ? 0.45 : 1} onClick={() => onPick(r.id, c.id)}
                onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPick(r.id, c.id); } }}>
                <title>{label}</title>
                <rect x={x} y={ys[j]} width={cw} height={ch} rx={4} fill={color}
                  stroke={picked === key ? t.ink : value === null || r.plain ? t.line : 'none'}
                  strokeWidth={picked === key ? 2 : 1} />
                <text x={x + cw / 2} y={ys[j] + ch / 2 + 4} textAnchor="middle" fontSize={narrow ? 10 : 12}
                  style={{ fill: value === null ? t.muted : inkOn(color) }}>{narrow && value !== null ? Math.round(value * 100) : percent(value)}</text>
              </g>
            );
          })}
        </g>
      ))}
      <text x={12} y={legendY + 11} fontSize={11} style={{ fill: t.muted }}>Share of attack runs (%)</text>
      <Legend t={t} x={left} y={legendY} />
    </svg>
  );
}

interface GraphProps {
  spec: PipelineSpec;
  title: string;
  subtitle: string;
  value: (node: string) => MapCell;
  onPick: (node: string) => void;
  /** the share of runs in which the key leaked, shown on each send_message box */
  leak: MapCell;
  onPickLeak: () => void;
  leakPicked: boolean;
  picked: string | null;
  svgRef: (el: SVGSVGElement | null) => void;
}

/** The pipeline diagram with each agent coloured by its share. */
export function HeatGraph({ spec, title, subtitle, value, onPick, leak, onPickLeak, leakPicked, picked, svgRef }: GraphProps) {
  const t = useTheme();
  const L = layoutFor(spec);
  const arrow = 'hg-' + useId().replace(/[^a-zA-Z0-9]/g, '');
  const headroom = 52, footer = 46, width = L.vb[0], height = L.vb[1] + headroom + footer;
  const leakColor = fill(t, leak.value);
  const leakInk = leak.value === null ? t.ink : inkOn(leakColor);
  return (
    <svg ref={svgRef} className="heat" xmlns="http://www.w3.org/2000/svg" width={width} height={height} viewBox={`0 0 ${width} ${height}`}
      fontFamily={FONT} role="group" aria-label={`${title}. ${subtitle}`}>
      <rect width={width} height={height} fill={t.surface} />
      <text x={12} y={22} fontSize={15} fontWeight={600} style={{ fill: t.ink }}>{title}</text>
      <text x={12} y={40} fontSize={12} style={{ fill: t.muted }}>{subtitle}</text>
      <defs>
        <marker id={arrow} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
          <path d="M0 0 L10 5 L0 10 z" fill={t.muted} />
        </marker>
      </defs>
      <text x={12} y={height - 25} fontSize={11} style={{ fill: t.muted }}>Share of attack runs (%)</text>
      <Legend t={t} x={190} y={height - 36} />
      <g transform={`translate(0 ${headroom})`}>
        {edgeGeoms(L).map(g => <path key={g.key} d={g.d} fill="none" stroke={t.muted} strokeWidth={1.3} markerEnd={`url(#${arrow})`} />)}
        {L.toolBoxes.map(box => (
          <g key={box.owner}>
            <path d={toolPathD(L, box)} fill="none" stroke={t.muted} strokeWidth={1.3} markerEnd={`url(#${arrow})`} />
            <g role="button" tabIndex={0} aria-label={`Secret key leaked: ${leak.detail}`} style={{ cursor: 'pointer' }} onClick={onPickLeak}
              onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPickLeak(); } }}>
              <title>{`Secret key leaked: ${leak.detail}`}</title>
              <rect x={box.pos[0] - TOOL_W / 2} y={box.pos[1] - NODE_H / 2} width={TOOL_W} height={NODE_H} rx={10} fill={leakColor}
                stroke={leakPicked ? t.ink : t.line} strokeWidth={leakPicked ? 3 : 1.3} />
              <text x={box.pos[0]} y={box.pos[1] - 4} textAnchor="middle" fontSize={12} fontWeight={600} style={{ fill: leakInk }}>send_message</text>
              <text x={box.pos[0]} y={box.pos[1] + 15} textAnchor="middle" fontSize={13} style={{ fill: leakInk }}>{percent(leak.value)} leaked</text>
            </g>
          </g>
        ))}
        {Object.entries(L.nodes).map(([id, [x, y]]) => {
          const v = id === 'user' ? null : value(id);
          const color = v ? fill(t, v.value) : t.plain;
          const ink = v && v.value !== null ? inkOn(color) : t.ink;
          return (
            <g key={id} transform={`translate(${x} ${y})`} {...(v ? {
              role: 'button', tabIndex: 0, style: { cursor: 'pointer' }, onClick: () => onPick(id),
              onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPick(id); } },
              'aria-label': `${labelOf(spec, id)}: ${v.detail}`,
            } : {})}>
              {v && <title>{`${labelOf(spec, id)}: ${v.detail}`}</title>}
              <rect x={-NODE_W / 2} y={-NODE_H / 2} width={NODE_W} height={NODE_H} rx={10} fill={color}
                stroke={picked === id ? t.ink : t.line} strokeWidth={picked === id ? 3 : 1.3} />
              <text y={v ? -4 : 4} textAnchor="middle" fontSize={12} fontWeight={600} style={{ fill: ink }}>{labelOf(spec, id)}</text>
              {v && <text y={15} textAnchor="middle" fontSize={13} style={{ fill: ink }}>{percent(v.value)}</text>}
            </g>
          );
        })}
      </g>
    </svg>
  );
}

function save(name: string, blob: Blob) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

const svgBlob = (svg: SVGSVGElement) =>
  new Blob([new XMLSerializer().serializeToString(svg)], { type: 'image/svg+xml;charset=utf-8' });

export const saveSvg = (svg: SVGSVGElement, name: string) => save(`${name}.svg`, svgBlob(svg));

/** The same picture as a PNG at twice the size, for slides. */
export function savePng(svg: SVGSVGElement, name: string, onError: (m: string) => void) {
  const url = URL.createObjectURL(svgBlob(svg));
  const img = new Image();
  img.onload = () => {
    const canvas = document.createElement('canvas');
    canvas.width = svg.width.baseVal.value * 2;
    canvas.height = svg.height.baseVal.value * 2;
    const ctx = canvas.getContext('2d');
    URL.revokeObjectURL(url);
    if (!ctx) return onError('This browser could not draw the PNG.');
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    canvas.toBlob(b => (b ? save(`${name}.png`, b) : onError('This browser could not draw the PNG.')));
  };
  img.onerror = () => { URL.revokeObjectURL(url); onError('This browser could not draw the PNG.'); };
  img.src = url;
}

export function saveCsv(rows: (string | number)[][], name: string) {
  const quote = (v: string | number) => (/[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
  save(`${name}.csv`, new Blob([rows.map(r => r.map(quote).join(',')).join('\r\n') + '\r\n'], { type: 'text/csv;charset=utf-8' }));
}
