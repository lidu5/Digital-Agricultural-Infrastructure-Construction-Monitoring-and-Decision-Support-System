import { useMemo, useState } from 'react'
import proj4 from 'proj4'
import { MapContainer, TileLayer, Marker, LayerGroup, LayersControl, useMapEvents } from 'react-leaflet'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { Copy, Check, AlertTriangle } from 'lucide-react'
import Input, { Select } from '../ui/Input'

/**
 * LocationInput — mode-switchable location capture for Project.
 *
 * Modes: 'utm' (default), 'decimal', 'map'. All modes resolve to the
 * same `value` object the API expects; the map click auto-detects the
 * UTM zone/hemisphere and fills those fields too.
 *
 * value = {
 *   input_mode, utm_zone, utm_hemisphere, utm_easting, utm_northing,
 *   datum, elevation, position_method, latitude, longitude,
 * }
 */

const ETH = { minLat: 3, maxLat: 15, minLon: 33, maxLon: 48 }

const DATUMS = [
  { id: 'wgs84', label: 'WGS84 (GPS)' },
  { id: 'adindan', label: 'Adindan (local datum)' },
]

const METHODS = [
  { id: 'gps', label: 'GPS', color: '#10b981', icon: '\u{1F6F0}\uFE0F' },        // 🛰
  { id: 'total_station', label: 'Total station', color: '#3b82f6', icon: '\u{1F4D0}' }, // 📐
  { id: 'map', label: 'Map', color: '#f59e0b', icon: '\u{1F5FA}\uFE0F' },       // 🗺
  { id: 'other', label: 'Other', color: '#64748b', icon: '\u{1F4CD}' },           // 📍
]

const methodIcon = (id) => {
  const m = METHODS.find((x) => x.id === id)
  const bg = m?.color ?? '#047857'
  const symbol = m?.icon ?? '\u{1F4CD}'
  return L.divIcon({
    className: '',
    html:
      `<div style="background:${bg};width:30px;height:30px;border-radius:50%;` +
      'border:2px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.45);' +
      `display:flex;align-items:center;justify-content:center;font-size:15px;">${symbol}</div>`,
    iconSize: [30, 30],
    iconAnchor: [15, 15],
  })
}

const utmDef = (zone, hemisphere, datum) =>
  datum === 'adindan'
    // Adindan UTM (clrk80 ellipsoid) -> WGS84 via Ethiopia-area shift
    ? `+proj=utm +zone=${zone} +ellps=clrk80 +towgs84=-166,-15,204,0,0,0,0 +units=m +no_defs`
    : `+proj=utm +zone=${zone} +datum=WGS84 +units=m +no_defs ${hemisphere === 'S' ? '+south' : '+north'}`

const zoneForLon = (lon) => Math.max(1, Math.min(60, Math.floor((lon + 180) / 6) + 1))

const inEthiopia = (lat, lon) =>
  lat >= ETH.minLat && lat <= ETH.maxLat && lon >= ETH.minLon && lon <= ETH.maxLon

const toDMS = (v, isLat) => {
  if (v === null || v === undefined || Number.isNaN(v)) return '—'
  const hemi = isLat ? (v >= 0 ? 'N' : 'S') : (v >= 0 ? 'E' : 'W')
  const a = Math.abs(v)
  const d = Math.floor(a)
  const mFull = (a - d) * 60
  const m = Math.floor(mFull)
  const s = ((mFull - m) * 60).toFixed(1)
  return `${d}°${String(m).padStart(2, '0')}′${String(s).padStart(4, '0')}″${hemi}`
}

function CopyButton({ text }) {
  const [done, setDone] = useState(false)
  if (!text || text === '—') return null
  return (
    <button
      type="button"
      title="Copy"
      onClick={() => {
        navigator.clipboard?.writeText(text)
        setDone(true)
        setTimeout(() => setDone(false), 1200)
      }}
      className="text-slate-400 hover:text-slate-700"
    >
      {done ? <Check size={13} /> : <Copy size={13} />}
    </button>
  )
}

function MapClickHandler({ onPick }) {
  useMapEvents({ click: (e) => onPick(e.latlng) })
  return null
}

export default function LocationInput({ value, onChange }) {
  const v = value
  const set = (patch) => onChange({ ...v, ...patch })

  // Resolve whatever input we have into a WGS84 point for preview/map.
  const { lat, lon, errors } = useMemo(() => {
    const errs = {}
    if (v.input_mode === 'utm') {
      const zone = parseInt(v.utm_zone, 10)
      const e = parseFloat(v.utm_easting)
      const n = parseFloat(v.utm_northing)
      if (!(zone >= 1 && zone <= 60)) errs.utm_zone = 'Zone 1–60'
      if (!(e >= 100000 && e <= 900000)) errs.utm_easting = '100,000–900,000'
      if (!(n >= 0 && n <= 10000000)) errs.utm_northing = '0–10,000,000'
      if (Object.keys(errs).length) return { lat: null, lon: null, errors: errs }
      try {
        const [lo, la] = proj4(utmDef(zone, v.utm_hemisphere, v.datum), 'EPSG:4326', [e, n])
        return { lat: la, lon: lo, errors: {} }
      } catch {
        return { lat: null, lon: null, errors: { utm: 'Could not convert UTM input.' } }
      }
    }
    const la = parseFloat(v.latitude)
    const lo = parseFloat(v.longitude)
    if (Number.isNaN(la) || Number.isNaN(lo)) return { lat: null, lon: null, errors: {} }
    if (la < -90 || la > 90) errs.latitude = '−90…90'
    if (lo < -180 || lo > 180) errs.longitude = '−180…180'
    if (Object.keys(errs).length) return { lat: null, lon: null, errors: errs }
    return { lat: la, lon: lo, errors: {} }
  }, [v])

  const warnings = useMemo(() => {
    if (lat === null) return []
    const w = []
    if (!inEthiopia(lat, lon)) {
      w.push('Point is outside Ethiopia — check zone, hemisphere and datum.')
      if (v.utm_zone && zoneForLon(lon) !== parseInt(v.utm_zone, 10)) {
        w.push(`Resolved longitude falls in UTM zone ${zoneForLon(lon)}, not ${v.utm_zone} — wrong zone?`)
      }
      if (v.utm_hemisphere === 'S' && lat > 0) {
        w.push('Southern hemisphere selected but point resolves north of the equator — check hemisphere.')
      }
    }
    return w
  }, [lat, lon, v.utm_zone, v.utm_hemisphere])

  const handleMapPick = ({ lat: la, lng: lo }) => {
    const zone = zoneForLon(lo)
    const hemisphere = la >= 0 ? 'N' : 'S'
    let utm = {}
    try {
      const [e, n] = proj4('EPSG:4326', utmDef(zone, hemisphere, v.datum), [lo, la])
      utm = { utm_easting: e.toFixed(3), utm_northing: n.toFixed(3) }
    } catch { /* keep lat/lon only */ }
    set({
      input_mode: 'map',
      latitude: la.toFixed(6), longitude: lo.toFixed(6),
      utm_zone: zone, utm_hemisphere: hemisphere, ...utm,
    })
  }

  const MODES = [
    { id: 'utm', label: 'UTM' },
    { id: 'decimal', label: 'Decimal lat/lon' },
    { id: 'map', label: 'Map click' },
  ]

  const utmSummary =
    v.utm_zone && v.utm_hemisphere && v.utm_easting && v.utm_northing
      ? `${v.utm_zone}${v.utm_hemisphere} ${Number(v.utm_easting).toLocaleString()}E ${Number(v.utm_northing).toLocaleString()}N`
      : '—'
  const decSummary = lat !== null ? `${lat.toFixed(6)}, ${lon.toFixed(6)}` : '—'
  const dmsSummary = lat !== null ? `${toDMS(lat, true)} ${toDMS(lon, false)}` : '—'

  return (
    <div className="space-y-4">
      {/* Mode selector */}
      <div className="flex gap-2">
        {MODES.map((m) => (
          <button
            key={m.id}
            type="button"
            onClick={() => set({ input_mode: m.id })}
            className={`px-3 py-1.5 text-sm rounded-md border ${
              v.input_mode === m.id
                ? 'bg-emerald-700 text-white border-emerald-700'
                : 'bg-white text-slate-600 border-slate-300 hover:border-slate-400'
            }`}
          >
            {m.label}
          </button>
        ))}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="space-y-4">
          {v.input_mode === 'utm' && (
            <>
              <div className="grid grid-cols-2 gap-4">
                <Select
                  label="Zone"
                  value={v.utm_zone}
                  onChange={(e) => set({ utm_zone: e.target.value })}
                >
                  {[36, 37, 38].map((z) => <option key={z} value={z}>{z}N</option>)}
                </Select>
                <Select
                  label="Hemisphere"
                  value={v.utm_hemisphere}
                  onChange={(e) => set({ utm_hemisphere: e.target.value })}
                >
                  <option value="N">N</option>
                  <option value="S">S</option>
                </Select>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <Input
                  label="Easting (m)"
                  type="number"
                  step="any"
                  value={v.utm_easting}
                  onChange={(e) => set({ utm_easting: e.target.value })}
                  placeholder="e.g., 445000"
                />
                <Input
                  label="Northing (m)"
                  type="number"
                  step="any"
                  value={v.utm_northing}
                  onChange={(e) => set({ utm_northing: e.target.value })}
                  placeholder="e.g., 1000000"
                />
              </div>
              <Select
                label="Datum"
                value={v.datum}
                onChange={(e) => set({ datum: e.target.value })}
              >
                {DATUMS.map((d) => <option key={d.id} value={d.id}>{d.label}</option>)}
              </Select>
            </>
          )}

          {v.input_mode === 'decimal' && (
            <div className="grid grid-cols-2 gap-4">
              <Input
                label="Latitude"
                type="number"
                step="any"
                value={v.latitude}
                onChange={(e) => set({ latitude: e.target.value })}
                placeholder="e.g., 9.145"
              />
              <Input
                label="Longitude"
                type="number"
                step="any"
                value={v.longitude}
                onChange={(e) => set({ longitude: e.target.value })}
                placeholder="e.g., 40.4897"
              />
            </div>
          )}

          {v.input_mode === 'map' && (
            <p className="text-sm text-slate-500 bg-slate-50 border border-slate-200 rounded-md p-3">
              Click the map to place the point. Zone and hemisphere are
              detected automatically and the UTM fields are filled in for you.
            </p>
          )}

          <div className="grid grid-cols-2 gap-4">
            <Input
              label="Elevation (m, optional)"
              type="number"
              step="any"
              value={v.elevation}
              onChange={(e) => set({ elevation: e.target.value })}
            />
            <Select
              label="Method"
              value={v.position_method}
              onChange={(e) => set({ position_method: e.target.value })}
            >
              <option value="">Select method</option>
              {METHODS.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
            </Select>
          </div>

          {/* Read-only summary + copy */}
          <div className="border border-slate-200 rounded-md divide-y divide-slate-100 text-sm">
            {[
              ['UTM', utmSummary],
              ['Decimal', decSummary],
              ['DMS', dmsSummary],
            ].map(([label, text]) => (
              <div key={label} className="flex items-center justify-between px-3 py-2">
                <span className="text-slate-500 w-16">{label}</span>
                <span className="font-mono text-slate-800 truncate">{text}</span>
                <CopyButton text={text} />
              </div>
            ))}
          </div>

          {Object.values(errors).map((e, i) => (
            <p key={i} className="text-xs text-red-600 flex items-center gap-1">
              <AlertTriangle size={12} /> {e}
            </p>
          ))}
          {warnings.map((w, i) => (
            <p key={i} className="text-xs text-amber-700 flex items-start gap-1">
              <AlertTriangle size={12} className="mt-0.5 flex-none" /> {w}
            </p>
          ))}
        </div>

        {/* Verification map */}
        <MapContainer
          center={lat !== null ? [lat, lon] : [9.145, 40.4897]}
          zoom={lat !== null ? 10 : 6}
          style={{ height: '320px', width: '100%' }}
          className="rounded-md border border-slate-200"
        >
          {/* key forces the control to remount so `checked` follows the mode —
              Map mode opens on Satellite, others on Streets */}
          <LayersControl position="topright" key={v.input_mode === 'map' ? 'sat' : 'osm'}>
            <LayersControl.BaseLayer checked={v.input_mode !== 'map'} name="Streets">
              <TileLayer
                attribution='&copy; OpenStreetMap contributors'
                url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
              />
            </LayersControl.BaseLayer>
            <LayersControl.BaseLayer checked={v.input_mode === 'map'} name="Satellite">
              <LayerGroup>
                <TileLayer
                  attribution="Tiles &copy; Esri"
                  url="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
                />
                <TileLayer
                  url="https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}"
                />
              </LayerGroup>
            </LayersControl.BaseLayer>
          </LayersControl>
          <MapClickHandler onPick={handleMapPick} />
          {lat !== null && (
            <Marker
              position={[lat, lon]}
              icon={methodIcon(v.position_method)}
            />
          )}
        </MapContainer>
      </div>
    </div>
  )
}

export const EMPTY_LOCATION = {
  input_mode: 'utm',
  utm_zone: 37,
  utm_hemisphere: 'N',
  utm_easting: '',
  utm_northing: '',
  datum: 'wgs84',
  elevation: '',
  position_method: '',
  latitude: '',
  longitude: '',
}
