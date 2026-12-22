import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { steadyPress } from './steadyPress'

/** jsdom has no layout: the button is a 100 × 20 box at the top, and the target of the release says what is there now. */
function pressable() {
  const onClick = vi.fn()
  render(
    <div onMouseDown={steadyPress}>
      <button type="button" onClick={onClick}>
        <span>Copiar</span>
      </button>
      <p>Aviso</p>
    </div>,
  )
  const button = screen.getByRole('button')
  vi.spyOn(button, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 100, 20))
  return { onClick, button, notice: screen.getByText('Aviso') }
}

const at = (clientX: number, clientY: number, button = 0) => ({ clientX, clientY, button })

describe('steadyPress', () => {
  it('counts the press when something else is under the pointer at the release, once', () => {
    const { onClick, notice } = pressable()
    fireEvent.mouseDown(screen.getByText('Copiar'), at(50, 10))
    fireEvent.mouseUp(notice, at(50, 10))
    expect(onClick).toHaveBeenCalledTimes(1)
    // The press is over: another release at the same place answers nothing.
    fireEvent.mouseUp(notice, at(50, 10))
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('leaves a release on the button to the click of the browser', () => {
    const { onClick, button } = pressable()
    fireEvent.mouseDown(button, at(50, 10))
    fireEvent.mouseUp(screen.getByText('Copiar'), at(50, 10))
    expect(onClick).not.toHaveBeenCalled()
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('sliding off the button gives up', () => {
    const { onClick, button, notice } = pressable()
    fireEvent.mouseDown(button, at(50, 10))
    fireEvent.mouseUp(notice, at(50, 60))
    expect(onClick).not.toHaveBeenCalled()
  })

  it('only the main mouse button presses and releases', () => {
    const { onClick, button, notice } = pressable()
    fireEvent.mouseDown(button, at(50, 10, 2))
    fireEvent.mouseUp(notice, at(50, 10))
    expect(onClick).not.toHaveBeenCalled()

    fireEvent.mouseDown(button, at(50, 10))
    fireEvent.mouseUp(notice, at(50, 10, 2))
    expect(onClick).not.toHaveBeenCalled()
    fireEvent.mouseUp(notice, at(50, 10))
    expect(onClick).toHaveBeenCalledTimes(1)
  })

  it('a button that left the page answers nothing', () => {
    const { onClick, button, notice } = pressable()
    fireEvent.mouseDown(button, at(50, 10))
    button.remove()
    fireEvent.mouseUp(notice, at(50, 10))
    expect(onClick).not.toHaveBeenCalled()
  })
})
