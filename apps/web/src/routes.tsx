import { Navigate, Outlet, createBrowserRouter, useLocation, type RouteObject } from "react-router";
import { ExplainPage } from "./components/Clarity";
import { Layout } from "./components/Layout";
import { AnswerPage, SummaryPage } from "./pages/Answer";
import { Loading } from "./components/ui";
import { setTimezone } from "./format";
import { ChatPage } from "./pages/Chat";
import { ConceptPage } from "./pages/Concept";
import { CoursePage } from "./pages/Course";
import { CoursesPage } from "./pages/Courses";
import { ExamsPage } from "./pages/Exams";
import { FailedPage } from "./pages/Failed";
import { FocusPage } from "./pages/Focus";
import { GuidePage } from "./pages/Guide";
import { HistoryPage } from "./pages/History";
import { HomePage } from "./pages/Home";
import { ArchivedPage } from "./pages/Archived";
import { ImportPage } from "./pages/Import";
import { CourseLibraryPage, LibraryPage, SourcePage } from "./pages/Library";
import { ConsentPage } from "./pages/Consent";
import { FromEmailPage } from "./pages/FromEmail";
import { JoinPage, RequestInvitationPage, SignInLinkPage } from "./pages/Join";
import { ForgotPasswordPage, NewPasswordPage } from "./pages/NewPassword";
import { LoginPage } from "./pages/Login";
import { NotePage, NotesPage } from "./pages/Notes";
import { CheatSheetPage } from "./pages/CheatSheet";
import { ReadinessPage } from "./pages/Readiness";
import { ReviewPage } from "./pages/Review";
import { ReviewRunPage } from "./pages/ReviewRun";
import { WarmUpPage } from "./pages/WarmUp";
import { FactsRoundPage } from "./pages/Facts";
import { SettingsPage } from "./pages/Settings";
import { ResultsPage } from "./pages/Results";
import { SignUpPage } from "./pages/SignUp";
import { SimulationPage } from "./pages/Simulations";
import { SuspendedPage } from "./pages/Suspended";
import { WeekPage } from "./pages/Week";
import { WelcomePage } from "./pages/Welcome";
import { NotFoundPage } from "./pages/NotFound";
import { useSession } from "./queries";

function RequireSession() {
  const session = useSession();
  const location = useLocation();
  if (session.isPending) {
    return (
      <div className="login">
        <Loading />
      </div>
    );
  }
  if (session.error || !session.data) {
    return <Navigate to={`/login?next=${encodeURIComponent(location.pathname + location.search)}${location.hash}`} replace />;
  }
  setTimezone(session.data.user.timezone);
  if (session.data.user.suspended) return <SuspendedPage />; // whatever the address
  // A new account starts with the first steps (2026-12-10); links to any other page still open it.
  if (session.data.user.onboarded_at === null && location.pathname === "/") return <Navigate to="/welcome" replace />;
  return <Outlet />;
}

const pages: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  { path: "/join", element: <JoinPage /> }, // an invitation link (ADR-016)
  { path: "/sign-up", element: <SignUpPage /> }, // without an invitation, while the operator has it open
  { path: "/request-invitation", element: <RequestInvitationPage /> },
  { path: "/forgot-password", element: <ForgotPasswordPage /> },
  { path: "/new-password", element: <NewPasswordPage /> },
  { path: "/sign-in-link", element: <SignInLinkPage /> }, // the operator's one-time link for a new password
  { path: "/from-email", element: <FromEmailPage /> }, // a link in a message about the account: undo or cancel
  { path: "/oauth/consent", element: <ConsentPage /> }, // an assistant signs in (OAuth, ADR-016 §9); asks for a session itself
  {
    element: <RequireSession />,
    children: [
      { path: "welcome", element: <WelcomePage /> }, // first run: no rail yet (UI direction, 2026-11-27)
      {
        element: <Layout />,
        children: [
          {
            errorElement: <FailedPage />, // the menu stays (2026-12-19)
            children: [
              { index: true, element: <HomePage /> },
              { path: "courses", element: <CoursesPage /> },
              { path: "courses/:courseId", element: <CoursePage /> },
              { path: "exams", element: <ExamsPage /> },
              { path: "exams/:targetId", element: <ReadinessPage /> },
              { path: "exams/:targetId/cheat-sheet", element: <CheatSheetPage /> },
              { path: "week", element: <WeekPage /> },
              { path: "concepts/:conceptId", element: <ConceptPage /> },
              { path: "review", element: <ReviewPage /> },
              { path: "review/now/:courseId", element: <ReviewRunPage /> },
              { path: "warm-up/:targetId", element: <WarmUpPage /> },
              { path: "review/facts/:courseId", element: <FactsRoundPage /> },
              { path: "simulations", element: <ResultsPage /> },
              { path: "simulations/:quizId", element: <SimulationPage /> },
              { path: "library", element: <LibraryPage /> },
              { path: "library/archived", element: <ArchivedPage /> },
              { path: "library/import", element: <ImportPage /> },
              { path: "library/course/:courseId", element: <CourseLibraryPage /> },
              { path: "library/:sourceId", element: <SourcePage /> },
              { path: "notes", element: <NotesPage /> },
              { path: "notes/:noteId", element: <NotePage /> },
              { path: "chat", element: <ChatPage /> },
              { path: "chat/:conversationId", element: <ChatPage /> },
              { path: "focus", element: <FocusPage /> },
              { path: "answer/:questionId", element: <AnswerPage /> },
              { path: "summary", element: <SummaryPage /> },
              { path: "explain", element: <ExplainPage /> },
              { path: "history", element: <HistoryPage /> },
              { path: "guide", element: <GuidePage /> },
              { path: "settings", element: <SettingsPage /> },
              { path: "*", element: <NotFoundPage /> },
            ],
          },
        ],
      },
    ],
  },
];

export const routes: RouteObject[] = [{ errorElement: <FailedPage whole />, children: pages }];

export const router = createBrowserRouter(routes);
