import { useState, useEffect, useMemo, Fragment } from 'react'
import { X, AlertTriangle, CheckCircle, Info, Search } from 'lucide-react'
import api from '../../api'
import Button from '../ui/Button'
import Card, { CardContent, CardHeader, CardTitle } from '../ui/Card'
import toast from 'react-hot-toast'
import { useAuth } from '../../contexts/AuthContext'

const d = (v) => parseFloat(v || 0)
const fmt = (n) =>
  new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n || 0)

export default function IPCBreakdownScreen({ ipc, onClose, onSaved }) {
  const { isAdmin } = useAuth()
  const [payload, setPayload] = useState(null)
  const [qty, setQty] = useState({})          // boq_item -> this-period qty string
  const [remarks, setRemarks] = useState({})  // boq_item -> remarks string
  const [reason, setReason] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [violations, setViolations] = useState([])
  const [search, setSearch] = useState('')
  const [dirty, setDirty] = useState(false)

  // warn before the tab closes with unsaved quantities
  useEffect(() => {
    if (!dirty) return undefined
    const handler = (e) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [dirty])

  const requestClose = () => {
    if (!dirty || window.confirm('Discard unsaved changes to this breakdown?')) onClose()
  }

  const url = `/contracts/ipcs/${ipc.ipc_id}/boq-breakdown/`

  useEffect(() => {
    api.get(url)
      .then((res) => {
        setPayload(res.data)
        const q = {}
        const r = {}
        res.data.lines.forEach((l) => {
          if (l.quantity_this_period !== null && l.quantity_this_period !== undefined) {
            q[l.boq_item] = String(l.quantity_this_period)
          }
          if (l.line_item_id) r[l.boq_item] = l.remarks || ''
        })
        setQty(q)
        setRemarks(r)
      })
      .catch((err) =>
        setLoadError(err.response?.data?.detail || 'Could not load the BOQ breakdown.')
      )
      .finally(() => setLoading(false))
  }, [url])

  const editable = payload?.editable || {}
  const canWrite = editable.allowed === true || (editable.allowed === 'admin' && isAdmin)

  // group visible lines by section, filtered by the search box
  const visibleSections = useMemo(() => {
    if (!payload) return []
    const term = search.trim().toLowerCase()
    const groups = []
    payload.lines.forEach((l) => {
      if (term && !`${l.item_no} ${l.description}`.toLowerCase().includes(term)) return
      const code = l.section_code || '—'
      const last = groups[groups.length - 1]
      if (last && last.code === code) last.lines.push(l)
      else groups.push({ code, lines: [l] })
    })
    return groups
  }, [payload, search])

  // Live totals so the user sees the verdict before saving.
  const live = useMemo(() => {
    if (!payload) return { total: 0, lines: {} }
    const lines = {}
    let total = 0
    payload.lines.forEach((l) => {
      const q = qty[l.boq_item]
      const qtyNum = q === '' || q === undefined ? null : parseFloat(q)
      const amount = qtyNum !== null && !isNaN(qtyNum)
        ? qtyNum * d(l.unit_rate_etb)
        : (l.amount_this_period !== null ? d(l.amount_this_period) : null)
      lines[l.boq_item] = amount
      if (amount !== null) total += amount
    })
    return { total, lines }
  }, [payload, qty])

  const certified = d(payload?.certified_amount)
  const diff = live.total - certified
  const tolerance = d(payload?.totals?.tolerance) || 1
  const balanced = Math.abs(diff) <= tolerance

  const save = async () => {
    setSaving(true)
    setViolations([])
    try {
      const lines = Object.entries(qty)
        .filter(([, v]) => v !== '' && v !== undefined && v !== null)
        .map(([boq_item, v]) => ({
          boq_item,
          quantity_this_period: v,
          remarks: remarks[boq_item] || '',
        }))
      const res = await api.put(url, { lines, reason })
      setDirty(false)
      toast.success(res.data.message, { duration: 5000 })
      onSaved?.()
      onClose()
    } catch (err) {
      const data = err.response?.data
      if (Array.isArray(data?.lines) && data.lines.length && data.lines[0].item_no) {
        setViolations(data.lines)
        toast.error(data.detail || 'Some quantities exceed the BOQ quantity.')
      } else {
        const msg = typeof data?.detail === 'string' ? data.detail
          : Array.isArray(data?.reason) ? data.reason[0]
          : typeof data?.lines === 'string' ? data.lines
          : err.message
        toast.error(String(msg))
      }
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return (
      <div className="fixed inset-0 bg-slate-900/40 backdrop-blur-sm z-50 flex items-center justify-center">
        <p className="text-white">Loading BOQ breakdown…</p>
      </div>
    )
  }

  return (
    <div className="fixed inset-0 bg-slate-900/40 backdrop-blur-sm z-50 overflow-y-auto">
      <div className="min-h-screen flex items-start justify-center p-4 py-10">
        <Card className="w-full max-w-6xl">
          <CardHeader>
            <div className="flex justify-between items-start">
              <div>
                <CardTitle>BOQ breakdown — IPC {payload?.ipc_number || ipc.ipc_number}</CardTitle>
                <p className="text-sm text-slate-500 mt-1">
                  Certified: <span className="font-semibold text-slate-700">{fmt(certified)} ETB</span>
                  {' · '}Paid: <span className="font-semibold text-slate-700">{fmt(d(payload?.paid_amount))} ETB</span>
                  {payload?.boq_status && (
                    <span className={`ml-2 px-2 py-0.5 rounded-full text-xs font-medium ${
                      payload.boq_status === 'complete' ? 'bg-green-100 text-green-700'
                      : payload.boq_status === 'mismatch' ? 'bg-amber-100 text-amber-700'
                      : 'bg-slate-100 text-slate-600'
                    }`}>
                      {payload.boq_status}
                    </span>
                  )}
                </p>
              </div>
              <button onClick={requestClose}><X className="w-5 h-5" /></button>
            </div>
          </CardHeader>
          <CardContent>
            {loadError ? (
              <p className="text-red-600 text-sm">{loadError}</p>
            ) : (
              <>
                {!canWrite && (
                  <div className="flex items-start gap-2 rounded-md bg-slate-50 border border-slate-200 px-3 py-2 text-xs text-slate-600 mb-3">
                    <Info className="w-3.5 h-3.5 mt-0.5 shrink-0" />
                    {editable.detail}
                  </div>
                )}
                {payload.warnings?.length > 0 && (
                  <div className="rounded-md bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-800 mb-3 space-y-0.5">
                    {payload.warnings.map((w, i) => (
                      <p key={i} className="flex items-start gap-1.5">
                        <AlertTriangle className="w-3.5 h-3.5 mt-0.5 shrink-0" /> {w}
                      </p>
                    ))}
                  </div>
                )}
                {violations.length > 0 && (
                  <div className="rounded-md bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-700 mb-3">
                    <p className="font-semibold mb-1">Quantities over the BOQ cap — nothing was saved:</p>
                    {violations.map((v) => (
                      <p key={v.item_no}>
                        {v.item_no}: asked {fmt(d(v.requested_qty))}, at most {fmt(d(v.allowed_qty))} left
                        (contract {fmt(d(v.contract_quantity))})
                      </p>
                    ))}
                  </div>
                )}

                <div className="relative mb-3">
                  <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                  <input
                    type="text"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="Search item no or description…"
                    className="w-full pl-9 pr-3 py-2 border border-slate-300 rounded text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                  />
                </div>
                {visibleSections.length === 0 && (
                  <p className="text-slate-500 text-sm py-6 text-center">No BOQ lines match this search.</p>
                )}
                <div className="overflow-x-auto">
                  <table className="w-full text-sm border-collapse">
                    <thead>
                      <tr className="border-b border-slate-200 text-left text-xs font-semibold text-slate-500 uppercase">
                        <th className="pb-2 pr-2 w-20">Item No</th>
                        <th className="pb-2 pr-2">Description</th>
                        <th className="pb-2 pr-2 text-right w-20">Rate</th>
                        <th className="pb-2 pr-2 text-right w-20">BOQ Qty</th>
                        <th className="pb-2 pr-2 text-right w-20">Prev. Qty</th>
                        <th className="pb-2 pr-2 w-24">This Period</th>
                        <th className="pb-2 pr-2 text-right w-24">Amount</th>
                        <th className="pb-2 pr-2 text-right w-20">Cum. Qty</th>
                        <th className="pb-2 pr-2 text-right w-20">Left</th>
                        <th className="pb-2 pr-2 text-right w-16">Fin %</th>
                        <th className="pb-2 w-32">Remarks</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleSections.map((sec) => (
                        <Fragment key={sec.code}>
                          <tr className="bg-slate-100/70">
                            <td colSpan={11} className="py-1.5 px-2 text-xs font-semibold text-slate-600">
                              Section {sec.code}
                            </td>
                          </tr>
                          {sec.lines.map((l) => {
                        const q = qty[l.boq_item]
                        const qtyNum = q === '' || q === undefined ? null : parseFloat(q)
                        const amount = live.lines[l.boq_item]
                        const newCum = d(l.previous_cumulative_qty) + (qtyNum || 0)
                        const left = d(l.contract_quantity) - newCum - d(l.later_cumulative_qty)
                        const over = qtyNum !== null && left < -0.0001
                        const filled = qtyNum !== null && qtyNum > 0
                        return (
                          <tr
                            key={l.boq_item}
                            className={`border-b border-slate-100 ${over ? 'bg-red-50' : filled ? 'bg-blue-50/40' : ''}`}
                          >
                            <td className="py-1.5 pr-2 font-mono text-xs text-slate-500">{l.item_no}</td>
                            <td className="py-1.5 pr-2 text-slate-700 max-w-[16rem]">
                              <div className="truncate" title={l.description}>{l.description}</div>
                              <div className="text-xs text-slate-400">{l.unit}</div>
                            </td>
                            <td className="py-1.5 pr-2 text-right tabular-nums text-xs text-slate-600">{fmt(d(l.unit_rate_etb))}</td>
                            <td className="py-1.5 pr-2 text-right tabular-nums text-slate-600">{fmt(d(l.contract_quantity))}</td>
                            <td className="py-1.5 pr-2 text-right tabular-nums text-slate-500">{fmt(d(l.previous_cumulative_qty))}</td>
                            <td className="py-1.5 pr-2">
                              <input
                                type="number"
                                step="any"
                                min="0"
                                value={q ?? ''}
                                readOnly={!canWrite}
                                onChange={(e) => { setDirty(true); setQty((p) => ({ ...p, [l.boq_item]: e.target.value })) }}
                                className={`w-full px-2 py-1 border rounded text-sm tabular-nums focus:outline-none focus:ring-2 focus:ring-blue-500 ${
                                  !canWrite ? 'bg-slate-50 text-slate-500'
                                  : over ? 'border-red-400 bg-red-50' : 'border-slate-300'
                                }`}
                              />
                            </td>
                            <td className="py-1.5 pr-2 text-right tabular-nums text-slate-700">
                              {amount !== null ? fmt(amount) : '—'}
                            </td>
                            <td className="py-1.5 pr-2 text-right tabular-nums text-slate-600">{fmt(newCum)}</td>
                            <td className={`py-1.5 pr-2 text-right tabular-nums ${left < -0.0001 ? 'text-red-600 font-semibold' : 'text-slate-600'}`}>
                              {fmt(left)}
                            </td>
                            <td className="py-1.5 pr-2 text-right tabular-nums text-xs text-slate-500">
                              {d(l.financial_progress_pct).toFixed(1)}%
                            </td>
                            <td className="py-1.5">
                              <input
                                type="text"
                                value={remarks[l.boq_item] || ''}
                                readOnly={!canWrite}
                                onChange={(e) => { setDirty(true); setRemarks((p) => ({ ...p, [l.boq_item]: e.target.value })) }}
                                className={`w-full px-2 py-1 border rounded text-sm focus:outline-none ${
                                  !canWrite ? 'bg-slate-50 border-slate-200 text-slate-500' : 'border-slate-300'
                                }`}
                              />
                            </td>
                          </tr>
                          )
                        })}
                        </Fragment>
                      ))}
                    </tbody>
                  </table>
                </div>

                {/* reason for paid-IPC admin edits */}
                {editable.allowed === 'admin' && canWrite && (
                  <div className="mt-4">
                    <label className="block text-sm font-medium text-slate-700 mb-1">
                      Reason for editing a paid IPC (required — stored in the revision log)
                    </label>
                    <input
                      type="text"
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      placeholder="e.g. Correction agreed with the engineer"
                      className="w-full px-3 py-2 border border-slate-300 rounded text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                  </div>
                )}

                <div className="mt-4 flex items-center justify-between rounded-md border px-4 py-3">
                  <div className="text-sm">
                    <span className="text-slate-500">Lines total: </span>
                    <span className={`font-semibold ${balanced ? 'text-green-700' : 'text-amber-600'}`}>
                      {fmt(live.total)} ETB
                    </span>
                    <span className="mx-2 text-slate-300">|</span>
                    <span className="text-slate-500">Certified: </span>
                    <span className="font-semibold text-slate-700">{fmt(certified)} ETB</span>
                    {live.total > 0 && (
                      balanced ? (
                        <span className="ml-3 text-green-600 text-xs font-medium">
                          <CheckCircle className="w-3.5 h-3.5 inline mr-1" />Matches
                        </span>
                      ) : (
                        <span className="ml-3 text-amber-600 text-xs">
                          <AlertTriangle className="w-3.5 h-3.5 inline mr-1" />
                          {diff > 0 ? `${fmt(diff)} over` : `${fmt(Math.abs(diff))} short`} (saves as mismatch)
                        </span>
                      )
                    )}
                  </div>
                  <div className="flex gap-3">
                    <Button type="button" variant="outline" onClick={requestClose}>Close</Button>
                    {canWrite && (
                      <Button
                        onClick={save}
                        disabled={saving || (editable.allowed === 'admin' && !reason.trim())}
                      >
                        {saving ? 'Saving…' : 'Save breakdown'}
                      </Button>
                    )}
                  </div>
                </div>
              </>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
