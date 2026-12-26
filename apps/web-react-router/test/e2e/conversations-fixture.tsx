import { createRoot } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router";
import { TeamDeviceProvider } from "~/sites/team/components/team-device";
import SerniaChatPage from "~/sites/team/routes/chat";

const router = createMemoryRouter(
  [{
    path: "/team/chat",
    element: <TeamDeviceProvider><SerniaChatPage /></TeamDeviceProvider>,
  }],
  {
    initialEntries: [location.search ? `/team/chat${location.search}` : {
      pathname: "/team/chat",
      state: { knowledgeSlug: "areas/inspections.md" },
    }],
  },
);

createRoot(document.getElementById("app")!).render(<RouterProvider router={router} />);
