import { useEffect, useRef } from 'react'
import { addLeaveGuard, subscribe } from '../store.js'
import { createScope } from '../editors/scope.js'
import { createPixelEditor } from '../editors/pixelEditor.js'
import markup from '../markup/pixels.html?raw'
import { PageContext } from '../components/common.jsx'

export default function PixelsPage() {
  const host = useRef(null)
  useEffect(() => {
    const node = host.current
    node.innerHTML = markup
    const scope = createScope()
    const editor = createPixelEditor(scope)
    const removeGuard = addLeaveGuard(editor.canLeave)
    const unsubscribe = subscribe(editor.sync)
    return () => { unsubscribe(); removeGuard(); scope.destroy(); node.innerHTML = '' }
  }, [])
  return (
    <>
      <PageContext withMap />
      <section id="page-pixels" className="page pixel-page" ref={host} />
    </>
  )
}
