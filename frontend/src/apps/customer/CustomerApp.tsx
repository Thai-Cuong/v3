import React from 'react'
import { QueryClientProvider } from '@tanstack/react-query'
import { queryClient } from '@/shared/api/queryClient'
import { CustomerProviders } from '@/apps/customer/shell/CustomerProviders'
import { CustomerShell } from '@/apps/customer/shell/CustomerShell'

export default function CustomerApp() {
  return (
    <QueryClientProvider client={queryClient}>
      <CustomerProviders>
        <CustomerShell />
      </CustomerProviders>
    </QueryClientProvider>
  )
}
