import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles/tokens.css';
import './styles/app.css';
import { App } from './App';
import { restoreDrafts } from './lib/drafts';
import { restoreQueue } from './lib/queueMirror';

void Promise.allSettled([restoreQueue(), restoreDrafts()]).finally(() =>
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  ),
);
