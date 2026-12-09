import '@astryxdesign/core/reset.css';
import '@astryxdesign/core/astryx.css';

import {StrictMode} from 'react';
import {createRoot} from 'react-dom/client';
import {Theme} from '@astryxdesign/core/theme';

import {themes, defaultThemeSlug} from './astryx-themes';
import {EpisodePage} from './EpisodePage';
import {IndexPage} from './IndexPage';
import type {PageData} from './types';

// Each page carries its own data as JSON, written by `tripwire tau site`. Reading it from the
// page (not fetching a file) is what lets the site open straight from disk, offline.
const dataElement = document.getElementById('tripwire-data');
const root = document.getElementById('root');
if (dataElement === null || root === null) {
  throw new Error('page is missing #tripwire-data or #root');
}
const data = JSON.parse(dataElement.textContent ?? '') as PageData;

createRoot(root).render(
  <StrictMode>
    <Theme theme={themes[defaultThemeSlug]} mode="system">
      {data.page === 'index' ? <IndexPage data={data} /> : <EpisodePage data={data} />}
    </Theme>
  </StrictMode>,
);
