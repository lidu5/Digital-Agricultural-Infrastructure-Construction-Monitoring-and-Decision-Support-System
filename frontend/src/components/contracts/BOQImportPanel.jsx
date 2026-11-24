import { useState } from 'react'
import { Download, Upload, CheckCircle, AlertTriangle, FileSpreadsheet } from 'lucide-react'
import api from '../../api'
import Button from '../ui/Button'
import Card, { CardContent, CardHeader, CardTitle } from '../ui/Card'
import Table, { TableHeader, TableBody, TableRow, TableHead, TableCell } from '../ui/Table'

const MAX_BYTES = 5 * 1024 * 1024

const fmt = (n) =>
  new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    .format(parseFloat(n || 0))

function ErrorTable({ rows, tone }) {
  const isWarning = tone === 'warning'
  return (
    <div className={`rounded-md border ${isWarning ? 'border-amber-200 bg-amber-50' : 'border-red-200 bg-red-50'}`}>
      <p className={`px-3 pt-2 text-xs font-semibold ${isWarning ? 'text-amber-800' : 'text-red-800'}`}>
        {isWarning ? 'Warnings' : 'Errors'} ({rows.length})
      </p>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-32">Sheet</TableHead>
            <TableHead className="w-20">Row</TableHead>
            <TableHead>Message</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((e, i) => (
            <TableRow key={i}>
              <TableCell className="text-xs font-mono">{e.sheet || '—'}</TableCell>
              <TableCell className="text-xs">{e.row || '—'}</TableCell>
              <TableCell className="text-xs">{e.message}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

function ComparisonBox({ comparison }) {
  if (!comparison) return null
  const { contract_amount, boq_total_excl_vat, boq_total_incl_vat, matches, difference_vs_excl_vat } = comparison
  const styles = {
    excl_vat: 'bg-green-50 border-green-300 text-green-800',
    incl_vat: 'bg-blue-50 border-blue-300 text-blue-800',
    none: 'bg-amber-50 border-amber-300 text-amber-800',
  }
  const labels = {
    excl_vat: 'BOQ total matches the contract amount (excl. VAT)',
    incl_vat: 'BOQ total matches the contract amount incl. VAT',
    none: 'BOQ total does not match the contract amount',
  }
  return (
    <div className={`rounded-md border px-3 py-2 text-sm ${styles[matches] || styles.none}`}>
      <p className="font-semibold">{labels[matches] || labels.none}</p>
      <p className="text-xs mt-1">
        Contract amount (excl. VAT): {fmt(contract_amount)} ETB · BOQ excl. VAT: {fmt(boq_total_excl_vat)} ETB
        · BOQ incl. VAT: {fmt(boq_total_incl_vat)} ETB
      </p>
      {matches === 'none' && (
        <p className="text-xs font-medium mt-0.5">
          Difference (contract − BOQ excl. VAT): {fmt(difference_vs_excl_vat)} ETB
        </p>
      )}
    </div>
  )
}

export default function BOQImportPanel({ contract, onImported }) {
  const [file, setFile] = useState(null)
  const [fileError, setFileError] = useState('')
  const [report, setReport] = useState(null)          // preview response
  const [result, setResult] = useState(null)          // confirm response
  const [banner, setBanner] = useState('')
  const [replaceAck, setReplaceAck] = useState(false)
  const [busy, setBusy] = useState(null)              // 'preview' | 'confirm' | null

  const endpoint = (action) => `/contracts/contracts/${contract.contract_id}/boq-import/${action}/`

  const serverMessage = (err, fallback) =>
    err?.response?.data?.detail ||
    (typeof err?.response?.data === 'string' ? err.response.data : null) ||
    err?.message || fallback

  const pickFile = (e) => {
    const f = e.target.files?.[0] || null
    setReport(null); setResult(null); setBanner(''); setReplaceAck(false)
    setFileError('')
    if (!f) { setFile(null); return }
    if (!f.name.toLowerCase().endsWith('.xlsx')) {
      setFile(null)
      setFileError('Only .xlsx files are accepted — save the filled SSIP BOQ template as an Excel Workbook (.xlsx).')
      return
    }
    if (f.size > MAX_BYTES) {
      setFile(null)
      setFileError(`The file is ${(f.size / 1024 / 1024).toFixed(1)} MB; the limit is 5 MB.`)
      return
    }
    setFile(f)
  }

  const upload = async (action, extra = {}) => {
    const data = new FormData()
    data.append('file', file)
    Object.entries(extra).forEach(([k, v]) => data.append(k, v))
    return api.post(endpoint(action), data, { headers: { 'Content-Type': 'multipart/form-data' } })
  }

  const runPreview = async () => {
    setBusy('preview'); setBanner(''); setReport(null); setResult(null); setReplaceAck(false)
    try {
      const res = await upload('preview')
      setReport(res.data)
    } catch (err) {
      setBanner(serverMessage(err, 'Preview failed. Check the file and try again.'))
    } finally {
      setBusy(null)
    }
  }

  const runConfirm = async () => {
    setBusy('confirm'); setBanner('')
    try {
      const res = await upload('confirm', { replace: replaceAck ? 'true' : 'false' })
      setResult(res.data)
      onImported?.()
    } catch (err) {
      const data = err?.response?.data
      if (data?.errors?.length) {
        setReport(data)   // parse-level errors returned as a report
      } else {
        setBanner(serverMessage(err, 'Import failed. Nothing was imported.'))
      }
    } finally {
      setBusy(null)
    }
  }

  const preview = report?.preview
  const replacement = report?.replacement || preview?.replacement
  const comparison = preview?.comparison
  const mustReplace = !!replacement?.has_boq
  const blocked = !!replacement?.blocked
  const confirmEnabled = !!report?.ok && !blocked && (!mustReplace || replaceAck) && !busy

  return (
    <Card>
      <CardHeader>
        <div className="flex justify-between items-center">
          <CardTitle>Import BOQ from Excel</CardTitle>
          <a
            href="/SSIP_BOQ_Template.xlsx"
            download="SSIP_BOQ_Template.xlsx"
            className="inline-flex items-center gap-1.5 text-sm text-blue-600 hover:underline"
          >
            <Download className="w-4 h-4" />
            Download template
          </a>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* file picker */}
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label className="block text-sm font-medium text-slate-700 mb-1">Filled SSIP BOQ workbook</label>
            <input
              type="file"
              accept=".xlsx"
              onChange={pickFile}
              className="block text-sm text-slate-600 file:mr-3 file:py-1.5 file:px-3 file:rounded file:border file:border-slate-300 file:text-sm file:bg-slate-50 hover:file:bg-slate-100"
            />
            <p className="text-[11px] text-slate-400 mt-1">Accepted: .xlsx only · max 5 MB</p>
          </div>
          <Button size="sm" onClick={runPreview} disabled={!file || !!busy}>
            <FileSpreadsheet className="w-4 h-4 mr-1" />
            {busy === 'preview' ? 'Checking…' : 'Preview import'}
          </Button>
        </div>

        {fileError && (
          <div className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
            <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {fileError}
          </div>
        )}
        {banner && (
          <div className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
            <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {banner}
          </div>
        )}

        {/* preview report */}
        {report && !report.ok && report.errors?.length > 0 && (
          <ErrorTable rows={report.errors} tone="error" />
        )}

        {report?.ok && preview && !result && (
          <div className="space-y-3">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">
              <div className="rounded-md bg-slate-50 px-3 py-2">
                <p className="text-xs text-slate-500">Bills</p>
                <p className="font-semibold">{preview.bills?.length ?? 0}</p>
              </div>
              <div className="rounded-md bg-slate-50 px-3 py-2">
                <p className="text-xs text-slate-500">Sections</p>
                <p className="font-semibold">{preview.section_count}</p>
              </div>
              <div className="rounded-md bg-slate-50 px-3 py-2">
                <p className="text-xs text-slate-500">Items</p>
                <p className="font-semibold">{preview.item_count}</p>
              </div>
              <div className="rounded-md bg-slate-50 px-3 py-2">
                <p className="text-xs text-slate-500">BOQ total</p>
                <p className="font-semibold">{fmt(preview.boq_total)} ETB</p>
              </div>
            </div>

            <ComparisonBox comparison={comparison} />

            {preview.bills?.length > 0 && (
              <div className="max-h-56 overflow-y-auto rounded-md border border-slate-200">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="w-16">Bill</TableHead>
                      <TableHead>Title</TableHead>
                      <TableHead className="text-right w-20">Sections</TableHead>
                      <TableHead className="text-right w-20">Items</TableHead>
                      <TableHead className="text-right w-40">Amount (ETB)</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {preview.bills.map((b) => (
                      <TableRow key={b.code}>
                        <TableCell className="font-mono text-xs">{b.code}</TableCell>
                        <TableCell className="text-sm">{b.title}</TableCell>
                        <TableCell className="text-right text-sm">{b.sections}</TableCell>
                        <TableCell className="text-right text-sm">{b.items}</TableCell>
                        <TableCell className="text-right text-sm tabular-nums">{fmt(b.amount)}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}

            {report.warnings?.length > 0 && <ErrorTable rows={report.warnings} tone="warning" />}

            {/* replacement / lock state */}
            {blocked ? (
              <div className="flex items-start gap-2 rounded-md border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800">
                <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {replacement.reason}
              </div>
            ) : mustReplace ? (
              <div className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-800 space-y-1.5">
                <p className="font-semibold">
                  This contract already has a BOQ ({replacement.existing_items} items) — importing will replace it.
                </p>
                {replacement.legacy_lines > 0 && (
                  <p className="text-xs">
                    {replacement.legacy_lines} legacy IPC line(s) will be exported to a CSV file first
                    (the path is shown after confirming).
                  </p>
                )}
                <label className="flex items-center gap-2 text-xs font-medium cursor-pointer">
                  <input
                    type="checkbox"
                    checked={replaceAck}
                    onChange={(e) => setReplaceAck(e.target.checked)}
                    className="rounded border-slate-400"
                  />
                  Replace the existing BOQ — I understand this cannot be undone.
                </label>
              </div>
            ) : null}

            {!blocked && (
              <Button onClick={runConfirm} disabled={!confirmEnabled}>
                <Upload className="w-4 h-4 mr-1.5" />
                {busy === 'confirm' ? 'Importing…' : mustReplace ? 'Confirm import (replace)' : 'Confirm import'}
              </Button>
            )}
          </div>
        )}

        {/* success */}
        {result && (
          <div className="rounded-md border border-green-300 bg-green-50 px-3 py-3 text-sm text-green-800 space-y-1">
            <p className="font-semibold flex items-center gap-2">
              <CheckCircle className="w-4 h-4" />
              Imported {result.sections} sections / {result.items} items — BOQ total {fmt(result.boq_total)} ETB.
            </p>
            <p className="text-xs">File: {result.file_name}{result.replaced_existing ? ' · replaced the previous BOQ' : ''}</p>
            {result.legacy_lines_removed > 0 && (
              <p className="text-xs">
                {result.legacy_lines_removed} legacy IPC line(s) exported to:{' '}
                <span className="font-mono break-all">{result.legacy_lines_csv}</span>
              </p>
            )}
            <p className="text-xs font-medium">The BOQ is now locked against manual edits.</p>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
