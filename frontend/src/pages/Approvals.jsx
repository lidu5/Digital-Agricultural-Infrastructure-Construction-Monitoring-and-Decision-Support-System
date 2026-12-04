import { useState, useEffect } from 'react'
import { Link, Navigate } from 'react-router-dom'
import { CheckCheck } from 'lucide-react'
import toast from 'react-hot-toast'
import api from '../api'
import { useAuth } from '../contexts/AuthContext'
import Card, { CardContent, CardHeader, CardTitle } from '../components/ui/Card'
import Table, { TableHeader, TableBody, TableRow, TableHead, TableCell } from '../components/ui/Table'
import Button from '../components/ui/Button'

const money = (v) =>
  new Intl.NumberFormat('en-US', { style: 'currency', currency: 'ETB', minimumFractionDigits: 0 }).format(v)

export default function Approvals() {
  const { canApprove } = useAuth()
  const [ipcs, setIpcs] = useState([])
  const [readings, setReadings] = useState([])
  const [selIpcs, setSelIpcs] = useState(new Set())
  const [selReadings, setSelReadings] = useState(new Set())
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)

  const load = () => {
    setLoading(true)
    api.get('/contracts/pending-approvals/')
      .then((res) => {
        setIpcs(res.data.ipcs)
        setReadings(res.data.physical_progress)
        setSelIpcs(new Set())
        setSelReadings(new Set())
      })
      .catch(() => toast.error('Failed to load pending approvals'))
      .finally(() => setLoading(false))
  }

  useEffect(() => { if (canApprove) load() }, [canApprove])

  const total = ipcs.length + readings.length
  const selected = selIpcs.size + selReadings.size

  const toggle = (setter) => (id) => setter((prev) => {
    const next = new Set(prev)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })

  const allSelected = total > 0 && selected === total
  const toggleAll = () => {
    if (allSelected) {
      setSelIpcs(new Set())
      setSelReadings(new Set())
    } else {
      setSelIpcs(new Set(ipcs.map((i) => i.id)))
      setSelReadings(new Set(readings.map((r) => r.id)))
    }
  }

  const approve = async () => {
    if (!selected) return
    if (!window.confirm(`Approve ${selected} record(s)? They will count toward progress figures.`)) return
    setBusy(true)
    try {
      const res = await api.post('/contracts/pending-approvals/', {
        ipcs: [...selIpcs],
        physical_progress: [...selReadings],
      })
      const { approved, failed } = res.data
      if (approved.length) toast.success(`Approved ${approved.length} record(s)`)
      if (failed.length) {
        const first = JSON.stringify(failed[0].errors)
        toast.error(`${failed.length} could not be approved: ${first}`, { duration: 8000 })
      }
      load()
    } catch (err) {
      console.error(err)
      toast.error('Approval failed')
    } finally {
      setBusy(false)
    }
  }

  const reject = async () => {
    if (!selected) return
    const reason = window.prompt(`Reason for sending back ${selected} record(s) to the engineer:`)
    if (reason === null) return
    if (!reason.trim()) {
      toast.error('A reason is required to reject.')
      return
    }
    setBusy(true)
    try {
      const res = await api.post('/contracts/pending-approvals/reject/', {
        ipcs: [...selIpcs],
        physical_progress: [...selReadings],
        reason: reason.trim(),
      })
      toast.success(`Sent back ${res.data.rejected.length} record(s)`)
      load()
    } catch (err) {
      console.error(err)
      toast.error('Reject failed')
    } finally {
      setBusy(false)
    }
  }

  if (!canApprove) return <Navigate to="/" replace />
  if (loading) return <div className="text-center py-12">Loading pending approvals...</div>

  return (
    <div className="space-y-6">
      <div className="flex justify-between items-center">
        <div>
          <h1 className="text-3xl font-bold text-slate-900">Pending Approvals</h1>
          <p className="text-slate-600 mt-1">
            Engineer submissions stay out of progress figures until approved here.
          </p>
        </div>
        <div className="flex items-center gap-3">
          {total > 0 && (
            <label className="flex items-center gap-2 text-sm text-slate-600">
              <input type="checkbox" checked={allSelected} onChange={toggleAll} />
              Select all ({total})
            </label>
          )}
          <Button variant="outline" onClick={reject} disabled={!selected || busy}>
            Reject selected ({selected})
          </Button>
          <Button onClick={approve} disabled={!selected || busy}>
            <CheckCheck className="w-4 h-4 mr-2" />
            Approve selected ({selected})
          </Button>
        </div>
      </div>

      {total === 0 && (
        <Card>
          <CardContent className="py-16 text-center text-slate-500">
            Nothing is waiting for approval.
          </CardContent>
        </Card>
      )}

      {ipcs.length > 0 && (
        <Card>
          <CardHeader><CardTitle>Interim Payment Certificates ({ipcs.length})</CardTitle></CardHeader>
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-10" />
                  <TableHead>Contract</TableHead>
                  <TableHead>IPC</TableHead>
                  <TableHead>Date</TableHead>
                  <TableHead className="text-right">Certified Amount</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {ipcs.map((i) => (
                  <TableRow key={i.id}>
                    <TableCell>
                      <input type="checkbox" checked={selIpcs.has(i.id)} onChange={() => toggle(setSelIpcs)(i.id)} />
                    </TableCell>
                    <TableCell>
                      <Link to={`/contracts/${i.contract_id}`} className="text-blue-600 hover:underline">
                        {i.contract_number}
                      </Link>
                    </TableCell>
                    <TableCell className="font-medium">{i.ipc_number}</TableCell>
                    <TableCell>{i.ipc_date ? new Date(i.ipc_date).toLocaleDateString() : 'N/A'}</TableCell>
                    <TableCell className="text-right tabular-nums">{money(i.certified_amount)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}

      {readings.length > 0 && (
        <Card>
          <CardHeader><CardTitle>Physical Progress Readings ({readings.length})</CardTitle></CardHeader>
          <CardContent className="p-0 overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-10" />
                  <TableHead>Contract</TableHead>
                  <TableHead>Item No</TableHead>
                  <TableHead>Description</TableHead>
                  <TableHead>Date</TableHead>
                  <TableHead className="text-right">Qty Completed</TableHead>
                  <TableHead>Submitted By</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {readings.map((r) => (
                  <TableRow key={r.id}>
                    <TableCell>
                      <input type="checkbox" checked={selReadings.has(r.id)} onChange={() => toggle(setSelReadings)(r.id)} />
                    </TableCell>
                    <TableCell>
                      <Link to={`/contracts/${r.contract_id}`} className="text-blue-600 hover:underline">
                        {r.contract_number}
                      </Link>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{r.item_no}</TableCell>
                    <TableCell className="text-sm max-w-xs truncate" title={r.description}>{r.description}</TableCell>
                    <TableCell>{r.record_date}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {parseFloat(r.actual_qty_completed).toLocaleString()} {r.unit}
                    </TableCell>
                    <TableCell>{r.recorded_by_name || 'N/A'}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}
    </div>
  )
}
