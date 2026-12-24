/**
 * SolidifyX Web 工作台前端应用挂载入口（包裹全局错误边界与 StrictMode）。
 */
import React from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import "./styles.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorBoundary title="SolidifyX 工作台发生未捕获界面异常">
      <App />
    </ErrorBoundary>
  </React.StrictMode>
);
