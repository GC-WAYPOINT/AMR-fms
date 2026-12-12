import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './control/control.css'   // 테마의 바탕. 화면별 CSS 는 그 뒤에 온다
import './App.css'
import App from './App.jsx'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
