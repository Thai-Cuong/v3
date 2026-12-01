import React from 'react'
import { KeyValueGrid, PageHeader, SectionPanel, StatusText } from '@/components/ui'

export interface PageScaffoldProps {
  title: string
  subtitle: string
  routePath: string
  phaseBadge: string
  capabilities: string[]
}

export function PageScaffold({
  title,
  subtitle,
  routePath,
  phaseBadge,
  capabilities,
}: PageScaffoldProps) {
  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title={title}
        subtitle={subtitle}
        actions={
          <StatusText tone="info">
            {phaseBadge}
          </StatusText>
        }
      />

      <SectionPanel
        title="Phạm vi chức năng trên giao diện V3"
        subtitle="Bố cục chuẩn 1:1 theo Shopee Video Studio V2 Next, sẵn sàng kết nối dữ liệu từ OpenAPI V3."
      >
        <div className="flex flex-col gap-4 p-5">
          <KeyValueGrid
            items={[
              { label: 'Đường dẫn chuẩn', value: routePath, mono: true },
              { label: 'Trạng thái tích hợp', value: phaseBadge },
            ]}
          />
          <ul className="grid grid-cols-1 gap-2 text-[13px] text-ink-secondary md:grid-cols-2">
            {capabilities.map((cap) => (
              <li
                key={cap}
                className="flex items-start gap-2 rounded-lg border border-line-subtle bg-surface-subtle/50 px-3 py-2"
              >
                <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand" />
                <span>{cap}</span>
              </li>
            ))}
          </ul>
        </div>
      </SectionPanel>
    </div>
  )
}
