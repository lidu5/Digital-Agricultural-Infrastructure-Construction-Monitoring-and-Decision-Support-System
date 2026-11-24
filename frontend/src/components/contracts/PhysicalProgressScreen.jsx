import { useState, useEffect, useMemo } from 'react'
import { X, AlertTriangle, Search } from 'lucide-react'
import api from '../../api'
import Button from '../ui/Button'
import Card, { CardContent, CardHeader, CardTitle } from '../ui/Card'
import toast from 'react-hot-toast'

const d = (v) => parseFloat(v || 0)
const fmt = (n) =>
  new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n || 0)

export default function PhysicalProgressScreen({ contractId, onClose, onSaved }) {
  const [items, setItems] = useState([])
  const [recordDate, setRecordDate] = useState(new Date().toISOString().slice(0, 10))
  const [qty, setQty] = useState({})            // item_id -> cumulative qty string
  const [errors, setErrors] = useState({})      // item_id -> server message
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)

  useEffect(() => {
    if (!dirty) return undefined
    const handler = (e) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [dirty])

  const requestClose = () => {
    if (!dirty || window.confirm('Discard unsaved quantities?')) onClose()
  }

  useEffect(() => {
    api.get(`/contracts/boq-items/?contract=${contractId}`)
      .then((res) => setItems(res.data))
      .catch(() => toast.error('Could not load BOQ items.'))
      .finally(() => setLoading(false))
  }, [contractId])

  const visible = useMemo(() => {
    const term = search.trim().toLowerCase()
    if (!term) return items
    return items.filter((i) => `${i.item_no} ${i.description}`.toLowerCase().includes(term))
  }, [items, search])

  const filledCount = Object.values(qty).filter((v) => v !== '' && v !== undefined).length

  const save = async () => {
    if (!recordDate) { toast.error('Pick a record date first.'); return }
    setSaving(true)
    setErrors({})
    const jobs = items
      .filter((i) => qty[i.item_id] !== '' && qty[i.item_id] !== undefined)
      .map((i) =>
        api.post('/contracts/physical-progress/', {
          boq_item: i.item_id,
          record_date: recordDate,
          actual_qty_completed: qty[i.item_id],
        }).then(() => ({ item: i, ok: true }))
          .catch((err) => ({ item: i, ok: false, err }))
      )
    const results = await Promise.all(jobs)
    const failed = {}
    results.forEach((r) => {
      if (!r.ok) {
        const data = r.err.response?.data
        failed[r.item.item_id] =
          data?.actual_qty_completed?.[0] ||
          data?.record_date?.[0] ||
          data?.boq_item?.[0] ||
          data?.detail ||
          'Save failed.'
      }
    })
    setSaving(false)
    if (Object.keys(failed).length) {
      setErrors(failed)
      const saved = results.length - Object.keys(failed).length
      toast.error(`${saved} saved, ${Object.keys(failed).length} failed — fix the flagged lines and retry.`, { duration: 6000 })
      // remove the successfully-saved inputs so the retry only resends failures
      const remaining = { ...qty }
      results.forEach((r) => { if (r.ok) delete remaining[r.item.item_id] })
      setQty(remaining)
      onSaved?.()   // refresh so saved rows show up
    } else {
      setDirty(false)
      toast.success(`Physical progress saved for ${results.length} line(s).`)
      onSaved?.()
      onClose()
    }
  }

  if (loading) {
    return (
      <div className="fixed inset-0 bg-slate-900/40 backdrop-blur-sm z-50 flex items-center justify-center">
        <p className="text-white">Loading BOQ items…</p>
      </div>
    )
  }

  return (
    <div className="fixed inset-0 bg-slate-900/40 backdrop-blur-sm z-50 overflow-y-auto">
      <div className="min-h-screen flex items-start justify-center p-4 py-10">
        <Card className="w-full max-w-5xl">
          <CardHeader>
            <div className="flex justify-between items-center">
              <CardTitle>Record physical progress</CardTitle>
              <button onClick={requestClose}><X className="w-5 h-5" /></button>
            </div>
          </CardHeader>
          <CardContent>
            <div className="flex flex-wrap items-end gap-4 mb-3">
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Record date</label>
                <input
                  type="date"
                  value={recordDate}
                  onChange={(e) => setRecordDate(e.target.value)}
                  className="px-3 py-2 border border-slate-300 rounded text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
                {recordDate && recordDate > new Date().toISOString().slice(0, 10) && (
                  <p className="text-xs text-amber-600 mt-1 flex items-center gap-1">
                    <AlertTriangle className="w-3.5 h-3.5" />
                    This date is in the future — saving will still be allowed.
                  </p>
                )}
              </div>
              <p className="text-xs text-slate-500 pb-2 max-w-md">
                Enter the <span className="font-medium">cumulative</span> quantity completed for each line —
                never lower than an earlier record. Blank lines are skipped. Quantities above the BOQ
                quantity are allowed but flagged and capped at 100%.
              </p>
            </div>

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

            {visible.length === 0 ? (
              <p className="text-slate-500 text-sm py-6 text-center">
                {items.length ? 'No BOQ lines match this search.' : 'No BOQ items on this contract yet.'}
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm border-collapse">
                  <thead>
                    <tr className="border-b border-slate-200 text-left text-xs font-semibold text-slate-500 uppercase">
                      <th className="pb-2 pr-2 w-24">Item No</th>
                      <th className="pb-2 pr-2">Description</th>
                      <th className="pb-2 pr-2 text-right w-24">BOQ Qty</th>
                      <th className="pb-2 pr-2 text-right w-28">Latest Qty</th>
                      <th className="pb-2 pr-2 w-36">New Cumulative Qty</th>
                      <th className="pb-2 pr-2 text-right w-20">Done %</th>
                      <th className="pb-2 w-24">Flag</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visible.map((i) => {
                      const v = qty[i.item_id]
                      const qtyNum = v === '' || v === undefined ? null : parseFloat(v)
                      const boqQty = d(i.quantity)
                      const over = qtyNum !== null && !isNaN(qtyNum) && boqQty > 0 && qtyNum > boqQty
                      const pct = qtyNum !== null && !isNaN(qtyNum) && boqQty > 0
                        ? Math.min((qtyNum / boqQty) * 100, 100)
                        : null
                      return (
                        <tr key={i.item_id} className={`border-b border-slate-100 ${over ? 'bg-red-50' : qtyNum !== null ? 'bg-blue-50/40' : ''}`}>
                          <td className="py-1.5 pr-2 font-mono text-xs text-slate-500">{i.item_no}</td>
                          <td className="py-1.5 pr-2 text-slate-700 max-w-[18rem]">
                            <div className="truncate" title={i.description}>{i.description}</div>
                            <div className="text-xs text-slate-400">{i.unit}</div>
                          </td>
                          <td className="py-1.5 pr-2 text-right tabular-nums text-slate-600">{fmt(boqQty)}</td>
                          <td className="py-1.5 pr-2 text-right tabular-nums text-slate-500">
                            {fmt(d(i.cumulative_qty_completed))}
                            <span className="text-xs text-slate-400"> ({d(i.qty_completion_pct).toFixed(1)}%)</span>
                          </td>
                          <td className="py-1.5 pr-2">
                            <input
                              type="number"
                              step="any"
                              min="0"
                              placeholder={fmt(d(i.cumulative_qty_completed))}
                              value={v ?? ''}
                              onChange={(e) => { setDirty(true); setQty((p) => ({ ...p, [i.item_id]: e.target.value })) }}
                              className={`w-full px-2 py-1 border rounded text-sm tabular-nums focus:outline-none focus:ring-2 focus:ring-blue-500 ${
                                over ? 'border-red-400 bg-red-50' : 'border-slate-300'
                              }`}
                            />
                            {errors[i.item_id] && (
                              <p className="text-xs text-red-600 mt-0.5">{errors[i.item_id]}</p>
                            )}
                          </td>
                          <td className="py-1.5 pr-2 text-right tabular-nums text-slate-600">
                            {pct !== null ? `${pct.toFixed(1)}%` : '—'}
                          </td>
                          <td className="py-1.5">
                            {over && (
                              <span className="inline-flex items-center gap-1 text-xs font-medium text-red-700">
                                <AlertTriangle className="w-3.5 h-3.5" /> over BOQ
                              </span>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}

            <div className="mt-4 flex items-center justify-between rounded-md border px-4 py-3">
              <span className="text-sm text-slate-500">
                {filledCount} line(s) will be saved for {recordDate}
              </span>
              <div className="flex gap-3">
                <Button type="button" variant="outline" onClick={requestClose}>Close</Button>
                <Button onClick={save} disabled={saving || filledCount === 0}>
                  {saving ? 'Saving…' : 'Save progress'}
                </Button>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
