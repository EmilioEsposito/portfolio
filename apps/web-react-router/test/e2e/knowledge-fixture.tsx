import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import Knowledge from "~/sites/team/routes/knowledge";

createRoot(document.getElementById("app")!).render(<BrowserRouter><Knowledge /></BrowserRouter>);
