// Crawl through an open Phase AI Proxy gate with a Crawlee browser crawler (npm i crawlee playwright).
import { PlaywrightCrawler, ProxyConfiguration } from 'crawlee';

const proxyConfiguration = new ProxyConfiguration({
  proxyUrls: [process.env.PHASE_PROXY_BROWSER_URL ?? 'socks5://127.0.0.1:1080'],
});

const crawler = new PlaywrightCrawler({
  proxyConfiguration,
  // Bounds pages, not the bill: the docs count a billed request per tunnel (proxied connection),
  // and a browser opens several connections for one page.
  maxRequestsPerCrawl: 10,
  launchContext: {
    launchOptions: {
      // Keep WebRTC from sending UDP outside the proxy, which would show the host's own IP to the page.
      args: ['--force-webrtc-ip-handling-policy=disable_non_proxied_udp'],
    },
  },
  async requestHandler({ request, page, log }) {
    log.info(`${request.url}: ${await page.title()}`);
  },
});

await crawler.run(['https://example.com']);
