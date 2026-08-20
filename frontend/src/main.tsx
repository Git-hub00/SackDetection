import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { App } from './App'
import { ToastProvider } from './components/Toast'
import { SiteProvider } from './site/SiteProvider'
import { ThemeProvider } from './theme/ThemeProvider'
import { LiveProvider } from './ws/LiveContext'
import './index.css'

const root = document.getElementById('root')
if (!root) throw new Error('#root is missing from index.html')

// The theme is outermost: it writes `data-theme`/`data-skin` on the root element, and every
// other provider's markup is painted by the tokens those attributes select.
createRoot(root).render(
  <StrictMode>
    <ThemeProvider>
      <BrowserRouter>
        <LiveProvider>
          <SiteProvider>
            <ToastProvider>
              <App />
            </ToastProvider>
          </SiteProvider>
        </LiveProvider>
      </BrowserRouter>
    </ThemeProvider>
  </StrictMode>,
)
