import { Component, type ReactNode } from "react";

interface State {
  error: Error | null;
}

/** A display fault must never look like a quiet plant: show it instead of a blank screen. */
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  render() {
    if (this.state.error) {
      return (
        <div className="fatal">
          <h1>表示系エラー — 観測状態を表示できません</h1>
          <p>DISPLAY FAULT · THIS IS NOT AN OBSERVATION RESULT</p>
          <pre>{String(this.state.error.stack ?? this.state.error)}</pre>
          <button onClick={() => location.reload()}>再読み込み</button>
        </div>
      );
    }
    return this.props.children;
  }
}
