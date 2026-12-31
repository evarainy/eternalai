import type { ReactElement } from 'react';
import { render } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import { App as AntApp, ConfigProvider } from 'antd';
import { createTestQueryClient } from './queryClient';

export function renderAdminPage(page: ReactElement) {
  const queryClient = createTestQueryClient();
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <AntApp>
        <QueryClientProvider client={queryClient}>
          {page}
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>,
  );
}
