import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { steadyPress } from './steadyPress'

/** jsdom has no layout: the button is a 100 × 20 box whose top the test moves, as a notice above it would. */
function pressable() {
  const onClick = vi.fn()
  render(
    <div onMouseDown={steadyPress}>
      <button type="button" onClick={onClick}>
        <span>Copiar</span>
      </button>
      <p>Embaixo</p>
    </div>,
  )
  const button = screen.getByRole('button')
  let top = 0
  vi.spyOn(button, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, top, 100, 20))
  return { onClick, button, below: screen.getByText('Embaixo'), moveTo: (y: number) => (top = y) }
}

const at = (clientX: number, clientY: number, button = 0) => ({ clientX, clientY, button })

describe('steadyPress', () => {
  it('counts the press when the page moves the button before the release, once', () => {
    const { onClick, below, moveTo } = pressable()
    fireEvent.mouseDown(screen.getByText('Copiar'), at(50, 10))
    moveTo(82)
    fireEvent.mouseUp(below, at(50, 10))
    expect(onClick).toHaveBeenCalledTimes(1)
    // The press is over: another release at the same place answers nothing.
    fireEvent.mouseUp(below, at(50, 10))
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('leaves a release on the button to the click of the browser', () => {
    const { onClick, button } = pressable()
    fireEvent.mouseDown(button, at(50, 10))
    fireEvent.mouseUp(button, at(50, 10))
    expect(onClick).not.toHaveBeenCalled()
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('sliding off the button gives up, whether or not the page moved it', () => {
    const { onClick, button, below, moveTo } = pressable()
    fireEvent.mouseDown(button, at(50, 10))
    fireEvent.mouseUp(below, at(50, 60))
    fireEvent.mouseDown(button, at(50, 10))
    moveTo(82)
    fireEvent.mouseUp(below, at(50, 60))
    expect(onClick).not.toHaveBeenCalled()
  })

  it('something that opens over the button in place does not count as a move', () => {
    const { onClick, button, below } = pressable()
    fireEvent.mouseDown(button, at(50, 10))
    fireEvent.mouseUp(below, at(50, 10))
    expect(onClick).not.toHaveBeenCalled()
  })

  it('only the main mouse button presses and releases', () => {
    const { onClick, button, below, moveTo } = pressable()
    fireEvent.mouseDown(button, at(50, 10, 2))
    moveTo(82)
    fireEvent.mouseUp(below, at(50, 10))
    expect(onClick).not.toHaveBeenCalled()

    moveTo(0)
    fireEvent.mouseDown(button, at(50, 10))
    moveTo(82)
    fireEvent.mouseUp(below, at(50, 10, 2))
    expect(onClick).not.toHaveBeenCalled()
    fireEvent.mouseUp(below, at(50, 10))
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('a button that left the page answers nothing', () => {
    const { onClick, button, below } = pressable()
    fireEvent.mouseDown(button, at(50, 10))
    button.remove()
    vi.mocked(button.getBoundingClientRect).mockReturnValue(new DOMRect())
    fireEvent.mouseUp(below, at(50, 10))
    expect(onClick).not.toHaveBeenCalled()
  })
})
