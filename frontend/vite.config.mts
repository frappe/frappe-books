import vue from '@vitejs/plugin-vue';
import { existsSync } from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';

const frontendRoot = import.meta.dirname;
const appRoot = path.resolve(frontendRoot, '..');
const siteUrl = process.env.BOOKS_SITE_URL ?? 'http://localhost:8000';
const siteName = new URL(siteUrl).hostname;
const siteProxy = {
  target: siteUrl,
  // frappe-ui names the site after the page's host; use the proxied site instead.
  headers: { 'X-Frappe-Site-Name': siteName },
};
const base = '/assets/frappe_books/books/';
const devEntry = ['@vite/client', 'src/web/main.ts']
  .map((entry) => `<script type="module" src="${base}${entry}"></script>`)
  .join('');
// The site renders /books from this template, which `yarn build` writes.
const pageTemplate = path.resolve(appRoot, 'frappe_books/www/books.html');

/** A page load: a document or frame navigation, or a request for HTML without fetch metadata. */
function isPageRequest(req: IncomingMessage): boolean {
  const destination = req.headers['sec-fetch-dest'];
  if (destination) {
    return destination === 'document' || destination === 'iframe';
  }

  return req.headers.accept?.includes('text/html') ?? false;
}

/** The site's session cookie and caching headers, which the page response carries on. */
function copySiteHeaders(page: Response, res: ServerResponse) {
  const cookies = page.headers.getSetCookie();
  if (cookies.length) res.setHeader('set-cookie', cookies);
  const cacheControl = page.headers.get('cache-control');
  if (cacheControl) res.setHeader('cache-control', cacheControl);
}

/**
 * Serve `/books` pages from the site, which renders the boot into index.html,
 * with the built entry swapped for the dev one.
 */
function sitePages(): Plugin {
  return {
    name: 'books-site-pages',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = req.url ?? '';
        if (!isPageRequest(req) || !/^\/books(\/|\?|$)/.test(url)) {
          return next();
        }

        if (!existsSync(pageTemplate)) {
          res.statusCode = 500;
          res.setHeader('content-type', 'text/plain');
          res.end(
            `${pageTemplate} is missing. Run \`yarn build\` in frontend once, then reload.`
          );
          return;
        }

        fetch(new URL(url, siteUrl), {
          headers: {
            cookie: req.headers.cookie ?? '',
            'X-Frappe-Site-Name': siteName,
          },
          redirect: 'manual',
        })
          .then(async (page) => {
            copySiteHeaders(page, res);
            const location = page.headers.get('location');
            if (location) {
              const { pathname, search } = new URL(location, siteUrl);
              // Frappe redirects guests with a 301, which browsers cache.
              res.writeHead(302, { location: pathname + search }).end();
              return;
            }

            const html = (await page.text()).replace(
              /<script type="module"[^>]*src="[^"]*\/books\/assets\/[^"]*"><\/script>/,
              devEntry
            );
            res.statusCode = page.status;
            res.setHeader('content-type', 'text/html');
            res.end(html);
          })
          .catch(next);
      });
    },
  };
}

export default defineConfig(async () => {
  const { lucideIconsPlugin } =
    await import('frappe-ui/vite/lucideIconsPlugin');

  return {
    base,
    plugins: [lucideIconsPlugin(), vue(), sitePages()],
    resolve: {
      alias: {
        fyo: path.resolve(frontendRoot, 'fyo'),
        src: path.resolve(frontendRoot, 'src'),
        schemas: path.resolve(frontendRoot, 'schemas'),
        models: path.resolve(frontendRoot, 'models'),
        utils: path.resolve(frontendRoot, 'utils'),
        reports: path.resolve(frontendRoot, 'reports'),
        // `frappe-ui/experimental` fails vue-tsc (frappe/frappe-ui#1247).
        'frappe-ui-command-palette': path.resolve(
          frontendRoot,
          'node_modules/frappe-ui/experimental/CommandPalette/index.ts'
        ),
        'frappe-ui-accordion': path.resolve(
          frontendRoot,
          'node_modules/frappe-ui/experimental/Accordion/index.ts'
        ),
      },
    },
    define: {
      'import.meta.env.VITE_ROUTER_BASE': JSON.stringify('/books/'),
    },
    build: {
      outDir: path.resolve(appRoot, 'frappe_books/public/books'),
      emptyOutDir: true,
      sourcemap: false,
      // Class static blocks need Safari 16.4.
      target: 'es2020',
      // Vite's default browser target; es2020 would add fallbacks for every oklch color.
      cssTarget: [
        'chrome111',
        'edge111',
        'firefox114',
        'safari16.4',
        'ios16.4',
      ],
    },
    server: {
      port: 6969,
      proxy: {
        '/api': siteProxy,
        // Leave `base` to Vite.
        '^/assets/(?!frappe_books/books/)': siteProxy,
        '/files': siteProxy,
        '/private/files': siteProxy,
        // The site's login page, print view, app switcher and the Desk it opens.
        '/login': siteProxy,
        '/printview': siteProxy,
        '/apps': siteProxy,
        '/desk': siteProxy,
        '/website_script.js': siteProxy,
      },
    },
  };
});
