import { Component, type ReactNode } from 'react'

interface LoadBoundaryProps {
  /** What the failed piece shows in its place; the rest of the page, the shell and the import queue stay up. */
  fallback: (error: unknown) => ReactNode
  children: ReactNode
}

/**
 * Keeps a failed on-demand piece of the shell (the help drawer's body, the confirmation dialog: a chunk that did not
 * load after a deploy or a network drop) from taking the whole page with it, which would unmount the import queue.
 */
export class LoadBoundary extends Component<LoadBoundaryProps, { failed: boolean; error: unknown }> {
  state = { failed: false, error: null as unknown }

  static getDerivedStateFromError(error: unknown) {
    return { failed: true, error }
  }

  componentDidCatch(error: unknown) {
    console.error(error)
  }

  render() {
    return this.state.failed ? this.props.fallback(this.state.error) : this.props.children
  }
}
