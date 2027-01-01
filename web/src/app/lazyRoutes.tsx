import { lazy } from 'react';
import type { ComponentType } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';

type AppsTab = 'systems' | 'plaza' | 'mine';

function resolveAppsTab(tabParam: string | null, hash: string): AppsTab {
  if (tabParam === 'systems' || tabParam === 'plaza' || tabParam === 'mine') return tabParam;
  if (hash === '#my-skills') return 'mine';
  return 'systems';
}

/**
 * 只在通过 ProtectedRoute 后才下载 Ant App 上下文和壳层。它持续包住 AppShell 的 Outlet，保持页面对
 * AntApp.useApp() 的既有使用方式，而未认证和启动确认态不会触发这个模块。
 */
const LazyAuthenticatedAppShell = lazy(() =>
  import('./AppShell').then(({ AuthenticatedAppShell }) => ({
    default: AuthenticatedAppShell,
  })),
);
const LazyAISchedulesPage = lazy(() => import('../features/ai-schedules/AISchedulesPage'));
const LazyAccountBindingsPage = lazy(() => import('../features/apps/AccountBindingsPage'));
const LazyAppsPage = lazy(() => Promise.all([
  import('../features/apps/AppsPage'),
  import('../features/my-skills/MySkillsSection'),
  import('../features/my-skills/SharedSkillsPlaza'),
  import('../features/background-jobs/ReportJobCard'),
]).then(([apps, mySkills, plaza, reportJob]) => ({
  default: function AppsWithMySkills() {
    const [searchParams] = useSearchParams();
    const { hash } = useLocation();
    const tab = resolveAppsTab(searchParams.get('tab'), hash);
    const renderExportJob = (jobId: string, onDismiss: () => void) => (
      <reportJob.ReportJobCard key={jobId} jobId={jobId} onDismiss={onDismiss} />
    );
    return (
      <apps.default
        actions={<Link className="wb-btn wb-btn-quiet" to="/ai-schedules">AI 定时巡检</Link>}
        hideSystems={tab !== 'systems'}
        lead={(
          <nav aria-label="软件中心" className="wb-seg">
            <Link aria-current={tab === 'systems' ? 'page' : undefined} to="/apps?tab=systems">业务系统</Link>
            <Link aria-current={tab === 'plaza' ? 'page' : undefined} to="/apps?tab=plaza">功能广场</Link>
            <Link aria-current={tab === 'mine' ? 'page' : undefined} to="/apps?tab=mine">我的功能</Link>
          </nav>
        )}
        extra={tab === 'plaza'
          ? <plaza.SharedSkillsPlaza renderExportJob={renderExportJob} />
          : tab === 'mine'
            ? <mySkills.MySkillsSection renderExportJob={renderExportJob} />
            : undefined}
      />
    );
  },
})));
const LazyKnowledgePage = lazy(() => import('../features/admin-knowledge/KnowledgePage'));
const LazyLeaderRosterPage = lazy(() => import('../features/leader-roster/LeaderRosterPage'));
const LazyMemoriesPage = lazy(() => import('../features/memories/MemoriesPage'));
const LazyMessagesPage = lazy(() => import('../features/messages/MessagesPage'));
const LazyWorkDispatchPage = lazy(() =>
  import('../features/work-dispatch/WorkDispatchPage'),
);
const LazyWorkObjectSeriesPage = lazy(() => import('../features/work-dispatch/WorkObjectSeriesPage'));
const LazyWorkObjectSearchPage = lazy(() =>
  import('../features/work-dispatch/WorkObjectSearchPage'),
);
const LazyBindingsPage = lazy(() => import('../pages/admin/BindingsPage'));
const LazyRegistryPage = lazy(() => import('../pages/admin/RegistryPage'));
const LazyTasksPage = lazy(() => import('../pages/admin/TasksPage'));
const LazyChatPage = lazy(() => import('../pages/ChatPage'));
const LazyHealthPage = lazy(() => import('../pages/HealthPage'));
const LazyLoginPage = lazy(() => import('../pages/LoginPage'));
const LazyWorkObjectsPage = lazy(() => import('../pages/WorkObjectsPage'));

export interface LazyRouteComponents {
  LazyAuthenticatedAppShell: ComponentType;
  LazyAISchedulesPage: ComponentType;
  LazyAccountBindingsPage: ComponentType;
  LazyAppsPage: ComponentType;
  LazyBindingsPage: ComponentType;
  LazyChatPage: ComponentType;
  LazyHealthPage: ComponentType;
  LazyKnowledgePage: ComponentType;
  LazyLeaderRosterPage: ComponentType;
  LazyLoginPage: ComponentType;
  LazyMemoriesPage: ComponentType;
  LazyMessagesPage: ComponentType;
  LazyRegistryPage: ComponentType;
  LazyTasksPage: ComponentType;
  LazyWorkDispatchPage: ComponentType;
  LazyWorkObjectSearchPage: ComponentType;
  LazyWorkObjectSeriesPage: ComponentType;
  LazyWorkObjectsPage: ComponentType;
}

/** The production route modules; tests may supply controlled loaders without changing route semantics. */
export const lazyRouteComponents: LazyRouteComponents = {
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
};
