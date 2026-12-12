/** 组织功能广场列表：按登录世代隔离，身份复核期间暂停读取。 */

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import { listSharedSkills } from '../../api/userSkills';
import { useIdentityPending } from '../../app/identity';
import { useAuthStore } from '../../stores/authStore';

export function useSharedSkills() {
  const authStatus = useAuthStore((state) => state.status);
  const generation = useAuthStore((state) => state.generation);
  // Paused while the login is being confirmed (revalidation cancels what is in flight).
  const pending = useIdentityPending();
  return useQuery({
    queryKey: ['shared-skills', generation],
    queryFn: listSharedSkills,
    retry: false,
    enabled: authStatus === 'authenticated' && pending === null,
  });
}

/** 分享、同步、取消分享、管理员下架或运行发现广场功能变化后调用，让列表重新读取。 */
export function useRefreshSharedSkills(): () => void {
  const generation = useAuthStore((state) => state.generation);
  const queryClient = useQueryClient();
  return useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['shared-skills', generation] });
  }, [queryClient, generation]);
}
