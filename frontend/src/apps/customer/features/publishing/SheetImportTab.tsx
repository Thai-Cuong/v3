import React, { useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  Upload,
} from 'lucide-react'
import {
  downloadSheetTemplate,
  exportSheetJobs,
  useImportSheet,
  usePreviewSheet,
  type SheetImportResponse,
  type SheetPreviewResponse,
  type SheetSourceInput,
} from '@/api/queries/publishing'
import { useShellUI } from '@/apps/customer/shell/ShellUIProvider'
import { ApiError } from '@/shared/api/httpClient'
import { fmtShortDateTime } from '@/shared/format'
import {
  Button,
  EmptyState,
  FormField,
  Input,
  SectionPanel,
  StatusText,
} from '@/shared/ui'

function formatSheetSourceType(sourceType?: string): string {
  const key = String(sourceType || '').toLowerCase()
  if (key.includes('google')) return 'Google Sheets'
  if (key.includes('csv')) return 'File CSV'
  return 'File Excel'
}

export default function SheetImportTab({
  onImported,
}: {
  onImported?: () => void
}) {
  const { pushToast } = useShellUI()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [sheetUrl, setSheetUrl] = useState('')
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [lastSource, setLastSource] = useState<SheetSourceInput | null>(null)
  const [preview, setPreview] = useState<SheetPreviewResponse | null>(null)
  const [importSummary, setImportSummary] = useState<SheetImportResponse | null>(null)
  const [errorBanner, setErrorBanner] = useState<string | null>(null)
  const [downloadingTemplate, setDownloadingTemplate] = useState(false)
  const [exporting, setExporting] = useState(false)

  const previewMutation = usePreviewSheet()
  const importMutation = useImportSheet()

  const formatErr = (err: unknown): string => {
    if (err instanceof ApiError) return err.message
    if (err instanceof Error) return err.message
    return String(err)
  }

  const handleDownloadTemplate = async () => {
    setDownloadingTemplate(true)
    setErrorBanner(null)
    try {
      await downloadSheetTemplate()
      pushToast('success', 'Đã tải xuống file mẫu lịch đăng (.xlsx)')
    } catch (err) {
      const msg = formatErr(err)
      setErrorBanner(msg)
      pushToast('error', msg)
    } finally {
      setDownloadingTemplate(false)
    }
  }

  const handleExport = async () => {
    setExporting(true)
    setErrorBanner(null)
    try {
      await exportSheetJobs({})
      pushToast('success', 'Đã xuất danh sách lịch đăng ra file Excel (.xlsx)')
    } catch (err) {
      const msg = formatErr(err)
      setErrorBanner(msg)
      pushToast('error', msg)
    } finally {
      setExporting(false)
    }
  }

  const runPreview = async (source: SheetSourceInput) => {
    setErrorBanner(null)
    setImportSummary(null)
    try {
      const res = await previewMutation.mutateAsync(source)
      setPreview(res)
      setLastSource(source)
      pushToast(
        'success',
        `Đã đọc ${res.total_rows} dòng (${res.valid_rows} hợp lệ, ${res.error_rows} lỗi)`
      )
    } catch (err) {
      const msg = formatErr(err)
      setErrorBanner(msg)
      setPreview(null)
      pushToast('error', msg)
    }
  }

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setSelectedFile(file)
    void runPreview({ kind: 'file', file })
  }

  const handlePreviewGoogleSheet = () => {
    const trimmed = sheetUrl.trim()
    if (!trimmed) {
      setErrorBanner('Vui lòng dán link Google Sheets trước khi xem trước.')
      return
    }
    setSelectedFile(null)
    void runPreview({ kind: 'google_sheets', google_sheet_url: trimmed })
  }

  const handleImport = async () => {
    const source: SheetSourceInput | null =
      lastSource ??
      (selectedFile
        ? { kind: 'file', file: selectedFile }
        : sheetUrl.trim()
          ? { kind: 'google_sheets', google_sheet_url: sheetUrl.trim() }
          : null)

    if (!source) {
      setErrorBanner('Vui lòng tải lên file Excel/CSV hoặc dán link Google Sheets trước.')
      return
    }
    setErrorBanner(null)
    try {
      const res = await importMutation.mutateAsync(source)
      setImportSummary(res)
      pushToast(
        res.error_count > 0 || res.quota_blocked_count > 0 ? 'warning' : 'success',
        `Đã nhập ${res.created_count} bài đăng (bỏ qua ${res.skipped_count}, hết lượt đăng ${res.quota_blocked_count}, lỗi ${res.error_count})`
      )
      onImported?.()
    } catch (err) {
      const msg = formatErr(err)
      setErrorBanner(msg)
      pushToast('error', msg)
    }
  }

  const rows = preview?.rows ?? []
  const validRowsCount = preview?.valid_rows ?? 0

  return (
    <SectionPanel
      title="Nhập từ Excel / Google Sheets"
      subtitle="Tải file mẫu, điền lịch đăng rồi tải lên hoặc dán link Google Sheets để kiểm tra trước khi nhập."
      actions={
        <>
          <Button
            size="sm"
            variant="secondary"
            loading={downloadingTemplate}
            onClick={() => void handleDownloadTemplate()}
          >
            <Download className="h-3.5 w-3.5" /> Tải file mẫu (.xlsx)
          </Button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx,.csv"
            aria-label="Chọn file Excel hoặc CSV"
            className="hidden"
            onChange={handleFileChange}
          />
          <Button
            size="sm"
            variant="secondary"
            loading={previewMutation.isPending && selectedFile !== null}
            onClick={() => fileInputRef.current?.click()}
          >
            <Upload className="h-3.5 w-3.5" /> Tải lên Excel / CSV
          </Button>
          <Button
            size="sm"
            variant="ghost"
            loading={exporting}
            onClick={() => void handleExport()}
          >
            <FileSpreadsheet className="h-3.5 w-3.5" /> Xuất Excel
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-5 p-5">
        <div className="flex flex-wrap items-end gap-3">
          <FormField
            label="Link Google Sheets (bật chia sẻ công khai)"
            className="min-w-[280px] flex-1"
          >
            <Input
              value={sheetUrl}
              onChange={(e) => setSheetUrl(e.target.value)}
              placeholder="https://docs.google.com/spreadsheets/d/..."
            />
          </FormField>
          <Button
            variant="primary"
            loading={previewMutation.isPending && selectedFile === null}
            onClick={handlePreviewGoogleSheet}
          >
            <FileSpreadsheet className="h-3.5 w-3.5" /> Xem trước
          </Button>
        </div>

        {errorBanner && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-red-200 bg-red-50/75 px-4 py-3 text-[13px] text-red-800"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
            <span>{errorBanner}</span>
          </div>
        )}

        {importSummary && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-3 text-[13px] text-emerald-900">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
              <span>
                Kết quả nhập: <strong className="font-mono">{importSummary.created_count}</strong> đã tạo ·{' '}
                <strong className="font-mono">{importSummary.skipped_count}</strong> bỏ qua ·{' '}
                <strong className="font-mono">{importSummary.quota_blocked_count}</strong> hết lượt đăng ngày ·{' '}
                <strong className="font-mono">{importSummary.error_count}</strong> lỗi
              </span>
            </div>
          </div>
        )}

        {!preview || rows.length === 0 ? (
          <EmptyState
            icon={<FileSpreadsheet className="h-5 w-5" />}
            title="Chưa có dữ liệu xem trước"
            detail="Tải file Excel/CSV hoặc dán link Google Sheets rồi bấm Xem trước."
          />
        ) : (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-ink-muted">
              <span>
                Nguồn: <strong className="text-ink">{formatSheetSourceType(preview.source_type)}</strong> · Tổng{' '}
                <strong className="font-mono text-ink">{preview.total_rows}</strong> dòng ·{' '}
                <strong className="font-mono text-emerald-700">{preview.valid_rows}</strong> hợp lệ
                {preview.warning_rows > 0 ? ` · ${preview.warning_rows} cảnh báo` : ''}
                {preview.error_rows > 0 ? ` · ${preview.error_rows} lỗi` : ''}
              </span>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="ghost" onClick={() => setPreview(null)}>
                  Đóng xem trước
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={validRowsCount === 0}
                  loading={importMutation.isPending}
                  onClick={() => void handleImport()}
                >
                  <CheckCircle2 className="h-3.5 w-3.5" /> Nhập lịch đăng ({validRowsCount})
                </Button>
              </div>
            </div>

            <div className="overflow-x-auto rounded-xl border border-line">
              <table className="w-full min-w-[780px] border-collapse text-left text-[13px]">
                <thead>
                  <tr className="border-b border-line bg-surface-subtle/75 text-[12px] font-semibold text-ink-muted">
                    <th className="px-3.5 py-2.5">Dòng</th>
                    <th className="px-3.5 py-2.5">Tài khoản</th>
                    <th className="px-3.5 py-2.5">Video &amp; Mô tả</th>
                    <th className="px-3.5 py-2.5">Sản phẩm / Mix</th>
                    <th className="px-3.5 py-2.5">Giờ đăng</th>
                    <th className="px-3.5 py-2.5">Kiểm tra</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle bg-surface">
                  {rows.map((r) => {
                    const isError = r.validation_status === 'ERROR'
                    const isWarn = r.validation_status === 'WARNING'
                    const notes = isError ? (r.errors ?? []) : (r.warnings ?? [])
                    return (
                      <tr
                        key={r.row_number}
                        className={isError ? 'bg-red-50/40' : isWarn ? 'bg-amber-50/35' : undefined}
                      >
                        <td className="px-3.5 py-2.5 font-mono text-ink-muted">#{r.row_number}</td>
                        <td className="px-3.5 py-2.5 font-medium text-ink">
                          {r.account_name || '—'}
                        </td>
                        <td className="max-w-[260px] px-3.5 py-2.5">
                          <div
                            className="truncate font-mono text-[12px] text-ink"
                            title={r.video_source || r.video_id}
                          >
                            {r.video_id || r.video_source || '—'}
                          </div>
                          {r.caption && (
                            <div
                              className="mt-0.5 truncate text-[12px] text-ink-muted"
                              title={r.caption}
                            >
                              {r.caption}
                            </div>
                          )}
                        </td>
                        <td className="px-3.5 py-2.5 text-[12px]">
                          <div className="font-mono text-ink-secondary">
                            {r.item_id
                              ? `${r.shop_id ? `${r.shop_id}:` : ''}${r.item_id}`
                              : 'Không gắn SP'}
                          </div>
                          <div className="mt-0.5 text-[11.5px] text-ink-muted">
                            {r.preset_mix && r.preset_mix !== 'KHONG_MIX'
                              ? `Mix: ${r.preset_mix}`
                              : 'Không Mix'}
                          </div>
                        </td>
                        <td className="px-3.5 py-2.5 font-mono text-[12px] text-ink-secondary">
                          {r.scheduled_at
                            ? fmtShortDateTime(r.scheduled_at)
                            : r.scheduled_raw || 'Đăng ngay'}
                        </td>
                        <td className="px-3.5 py-2.5">
                          <StatusText tone={isError ? 'danger' : isWarn ? 'warning' : 'success'}>
                            {isError ? 'Lỗi' : isWarn ? 'Cảnh báo' : 'Hợp lệ'}
                          </StatusText>
                          {notes.length > 0 && (
                            <div className="mt-0.5 text-[11.5px] text-red-700">
                              {notes.join(' · ')}
                            </div>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </SectionPanel>
  )
}
