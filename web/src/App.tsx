import { Fragment, useEffect, useMemo } from 'react';
import type { ComponentType, ReactNode } from 'react';
import ConfigProvider from 'antd/es/config-provider';
import zhCN from 'antd/locale/zh_CN';
import {
  QueryClient,
  QueryClientProvider,
  useQueryClient,
} from '@tanstack/react-query';
import {
  BrowserRouter,
  Navigate,
  Outlet,
  Route,
  Routes,
  useLocation,
} from 'react-router-dom';
import { ApiError } from './api/mutator';
import { BootGate } from './app/BootGate';
import { IdentitySwitchOverlay } from './app/IdentitySwitchOverlay';
import { requestIdentityRecheck, useIdentityBootstrap, useIdentityRevalidation } from './app/identity';
import {
  lazyRouteComponents,
} from './app/lazyRoutes';
import type { LazyRouteComponents } from './app/lazyRoutes';
import { useReauthRestore } from './app/reauthRestore';
import { RouteLoadBoundary } from './app/RouteLoadingFallback';
import { useAppSessionRenewal, useSessionKeepalive } from './app/sessionKeepalive';
import { WORKBENCH_BUTTON_CONFIG, buildWorkbenchTheme } from './app/theme';
import { getReturnPath } from './pages/loginNavigation';
import {
  deskU8BudgetQueryKey,
  deskZhzxQueryKeyPrefix,
  passwordBindingQueryKey,
  subscribeU8BindingChanged,
  subscribeZhzxBindingChanged,
} from './shared/systems/passwordAccounts';
import {
  deskZhywDrilldownQueryPrefix,
  deskZhywSummaryQueryKey,
  deskZhywTodosQueryPrefix,
  subscribeZhywBindingChanged,
  zhywBindingKey,
} from './shared/systems/zhywBindingState';
import { useAIDockStore } from './stores/aiDockStore';
import { applyAppearance, resolveFxMode, useAppearanceStore } from './stores/appearanceStore';
import { useAuthStore } from './stores/authStore';

const queryClient = new QueryClient({
  defaultOptions: {
    mutations: {
      retry: false,
      // Never park a send while offline: resumed later, it could leave under another login.
      networkMode: 'always',
    },
    queries: {
      retry: (failureCount, error) =>
        error instanceof ApiError && error.status === 401 ? false : failureCount < 3,
    },
  },
});

export function AuthenticationEffects() {
  const status = useAuthStore((state) => state.status);
  const activeQueryClient = useQueryClient();

  // 刷新后向后端确认一次会话。恢复登录态以**后端确认**为准，不看任何客户端保存的状态。
  useIdentityBootstrap();
  const revalidationFailed = useIdentityRevalidation();
  useReauthRestore();

  useEffect(() => {
    const clearIdentityState = () => {
      // Remove synchronously: a later login must never be cleared by this promise.
      void activeQueryClient.cancelQueries();
      activeQueryClient.clear();
      useAIDockStore.getState().clearSession();
    };
    if (useAuthStore.getState().status === 'unauthenticated') clearIdentityState();
    return useAuthStore.subscribe((state, previous) => {
      if (state.status === 'unauthenticated' && previous.status !== 'unauthenticated') {
        clearIdentityState();
      }
    });
  }, [activeQueryClient]);

  // 贯穿登录会话监听同源标签页的 U8 / 综合业务绑定变更：即使当前标签页暂时离开首页也不会漏接广播。
  useEffect(() => {
    const offU8 = subscribeU8BindingChanged(() => {
      const gen = useAuthStore.getState().generation;
      const budgetKey = deskU8BudgetQueryKey(gen);
      const bindKey = passwordBindingQueryKey(gen, 'u8');
      void activeQueryClient.cancelQueries({ queryKey: budgetKey }).then(() => Promise.all([
        activeQueryClient.invalidateQueries({ queryKey: bindKey }),
        activeQueryClient.resetQueries({ queryKey: budgetKey }),
      ]));
    });
    const offZhyw = subscribeZhywBindingChanged(() => {
      const gen = useAuthStore.getState().generation;
      const summaryKey = deskZhywSummaryQueryKey(gen);
      const todosKey = deskZhywTodosQueryPrefix(gen);
      const drilldownKey = deskZhywDrilldownQueryPrefix(gen);
      const bindKey = zhywBindingKey(gen);
      void Promise.all([
        activeQueryClient.cancelQueries({ queryKey: summaryKey }),
        activeQueryClient.cancelQueries({ queryKey: todosKey }),
        activeQueryClient.cancelQueries({ queryKey: drilldownKey }),
      ]).then(() => Promise.all([
        activeQueryClient.invalidateQueries({ queryKey: bindKey }),
        activeQueryClient.resetQueries({ queryKey: summaryKey }),
        activeQueryClient.resetQueries({ queryKey: todosKey }),
        activeQueryClient.resetQueries({ queryKey: drilldownKey }),
      ]));
    });
    const offZhzx = subscribeZhzxBindingChanged(() => {
      const gen = useAuthStore.getState().generation;
      const zhzxPrefix = deskZhzxQueryKeyPrefix(gen);
      const bindKey = passwordBindingQueryKey(gen, 'zhzx');
      void activeQueryClient.cancelQueries({ queryKey: zhzxPrefix }).then(() => Promise.all([
        activeQueryClient.invalidateQueries({ queryKey: bindKey }),
        activeQueryClient.resetQueries({ queryKey: zhzxPrefix }),
      ]));
    });
    return () => {
      offU8();
      offZhyw();
      offZhzx();
    };
  }, [activeQueryClient]);

  return (
    <>
      <IdentitySwitchOverlay />
      {status === 'authenticated' && revalidationFailed ? (
        <div role="alert">
          <span>暂时无法确认登录状态</span>
          <button onClick={requestIdentityRecheck} type="button">重试</button>
        </div>
      ) : null}
    </>
  );
}

export function SessionKeepaliveBanner() {
  const message = useSessionKeepalive();
  return message === null ? null : <div role="status">{message}</div>;
}

export function AppSessionRenewal() {
  useAppSessionRenewal();
  return null;
}

/** Page-local state of the previous login never renders under a new one: remount per generation. */
function GenerationKeyed({ children }: { children: ReactNode }) {
  const generation = useAuthStore((state) => state.generation);
  return <Fragment key={generation}>{children}</Fragment>;
}

export function ProtectedRoute() {
  const status = useAuthStore((state) => state.status);
  const location = useLocation();

  // 还没问过后端时既不放行也不重定向——放行等于自称已登录，重定向就是刷新掉登录态那个 bug。
  if (status === 'unknown') {
    return <BootGate />;
  }

  if (status !== 'authenticated') {
    const from = location.pathname === '/apps' && location.hash === '#my-skills' && !location.search
      ? '/apps?tab=mine'
      : `${location.pathname}${location.search}`;
    return (
      <Navigate
        replace
        state={{ from }}
        to="/login"
      />
    );
  }

  return <Outlet />;
}

interface LoginRouteProps {
  LoginPageComponent?: ComponentType;
}

export function LoginRoute({
  LoginPageComponent = lazyRouteComponents.LazyLoginPage,
}: LoginRouteProps) {
  const status = useAuthStore((state) => state.status);
  const location = useLocation();

  // 否则已登录用户刷新时会先闪一下登录表单。
  if (status === 'unknown') {
    return <BootGate />;
  }

  return status === 'authenticated' ? (
    <Navigate replace to={getReturnPath(location.state)} />
  ) : (
    <LoginPageComponent />
  );
}

interface AppProps {
  routes?: LazyRouteComponents;
}

/** 独立同步 <html> 外观与前台可见状态：换肤或切时钟时不触发根 App 重渲染。 */
function AppearanceDomSync() {
  const skin = useAppearanceStore((state) => state.skin);
  const size = useAppearanceStore((state) => state.size);
  const clock = useAppearanceStore((state) => state.clock);
  const fx = useAppearanceStore((state) => state.fx);
  useEffect(() => {
    applyAppearance({ skin, size, clock, fx });
  }, [skin, size, clock, fx]);
  useEffect(() => {
    const syncVisibility = () => {
      document.documentElement.dataset.pageHidden = document.hidden ? 'true' : 'false';
    };
    syncVisibility();
    document.addEventListener('visibilitychange', syncVisibility);
    return () => {
      document.removeEventListener('visibilitychange', syncVisibility);
    };
  }, []);
  return null;
}

export default function App({ routes = lazyRouteComponents }: AppProps) {
  const {
    LazyAuthenticatedAppShell,
    LazyAISchedulesPage,
    LazyAccountBindingsPage,
    LazyAppsPage,
    LazyBindingsPage,
    LazyChatPage,
    LazyHealthPage,
    LazyKnowledgePage,
    LazyLeaderRosterPage,
    LazyLoginPage,
    LazyMemoriesPage,
    LazyMessagesPage,
    LazyRegistryPage,
    LazyTasksPage,
    LazyWorkDispatchPage,
    LazyWorkObjectSearchPage,
    LazyWorkObjectSeriesPage,
    LazyWorkObjectsPage,
  } = routes;
  // 根组件只订阅影响 AntD ConfigProvider 的字号与动效，皮肤与时钟由 AppearanceDomSync 独立同步。
  const size = useAppearanceStore((state) => state.size);
  const fx = useAppearanceStore((state) => state.fx);
  const fxMode = resolveFxMode(fx);
  const theme = useMemo(() => buildWorkbenchTheme(size, fxMode), [size, fxMode]);
  const wave = useMemo(() => ({ disabled: fxMode === 'lite' }), [fxMode]);
  return (
    <ConfigProvider
      button={WORKBENCH_BUTTON_CONFIG}
      locale={zhCN}
      theme={theme}
      wave={wave}
    >
      <AppearanceDomSync />
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <AuthenticationEffects />
          <SessionKeepaliveBanner />
          <AppSessionRenewal />
          <Routes>
            <Route
              path="/health"
              element={(
                <RouteLoadBoundary label="正在打开健康检查">
                  <LazyHealthPage />
                </RouteLoadBoundary>
              )}
            />
            <Route
              path="/login"
              element={(
                <RouteLoadBoundary label="正在打开登录页">
                  <LoginRoute LoginPageComponent={LazyLoginPage} />
                </RouteLoadBoundary>
              )}
            />
            <Route element={<ProtectedRoute />}>
              <Route path="/" element={<Navigate replace to="/chat" />} />
              <Route
                element={(
                  <RouteLoadBoundary label="正在准备工作台" surface="workspace">
                    <LazyAuthenticatedAppShell />
                  </RouteLoadBoundary>
                )}
              >
                <Route
                  path="/chat"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <GenerationKeyed><LazyChatPage /></GenerationKeyed>
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/search"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyWorkObjectSearchPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/work-objects"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyWorkObjectsPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/work-dispatch"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyWorkDispatchPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route path="/work-object-series" element={(
                  <RouteLoadBoundary label="正在打开周期任务"><LazyWorkObjectSeriesPage /></RouteLoadBoundary>
                )} />
                <Route
                  path="/apps"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <GenerationKeyed><LazyAppsPage /></GenerationKeyed>
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/ai-schedules"
                  element={(
                    <RouteLoadBoundary label="正在打开定时巡检">
                      <GenerationKeyed><LazyAISchedulesPage /></GenerationKeyed>
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/settings/bindings"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyAccountBindingsPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/settings/memories"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyMemoriesPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/messages"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyMessagesPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/admin/registry"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyRegistryPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/admin/tasks"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <GenerationKeyed><LazyTasksPage /></GenerationKeyed>
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/admin/knowledge"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <GenerationKeyed><LazyKnowledgePage /></GenerationKeyed>
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/admin/bindings"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyBindingsPage />
                    </RouteLoadBoundary>
                  )}
                />
                <Route
                  path="/admin/leader-roster"
                  element={(
                    <RouteLoadBoundary label="正在打开页面">
                      <LazyLeaderRosterPage />
                    </RouteLoadBoundary>
                  )}
                />
              </Route>
            </Route>
          </Routes>
        </BrowserRouter>
      </QueryClientProvider>
    </ConfigProvider>
  );
}
