import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './control.css'
import ControlApp from './ControlApp.jsx'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ControlApp />
  </StrictMode>,
)
