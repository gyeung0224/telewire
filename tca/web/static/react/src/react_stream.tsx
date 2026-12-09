// this is the entry point for the React Stream application
// the app code is put to ReactStreamApp.tsx so it can be tested separately
import { createRoot } from "react-dom/client";
import ReactStreamApp from "./ReactStreamApp";

createRoot(document.getElementById("app")!).render(<ReactStreamApp />);