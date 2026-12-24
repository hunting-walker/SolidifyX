/**
 * React 局部错误边界组件，隔离 3D 视口或子面板异常并提供一键恢复重置入口。
 */
import React from "react";

interface ErrorBoundaryProps {
  title?: string;
  compact?: boolean;
  onReset?: () => void;
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      hasError: true,
      message: error?.message || String(error) || "未知渲染异常",
    };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error("[SolidifyX ErrorBoundary]", error, info.componentStack);
  }

  private handleReset = () => {
    this.setState({ hasError: false, message: "" });
    this.props.onReset?.();
  };

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }

    const title = this.props.title || "界面渲染出现异常";
    return (
      <div className={this.props.compact ? "error-boundary-box compact" : "error-boundary-box"}>
        <div className="error-boundary-title">{title}</div>
        <div className="error-boundary-msg">{this.state.message}</div>
        <div className="error-boundary-actions">
          <button type="button" className="btn primary" onClick={this.handleReset}>
            重试恢复视图
          </button>
          <button type="button" className="btn" onClick={() => window.location.reload()}>
            刷新工作台页面
          </button>
        </div>
      </div>
    );
  }
}
