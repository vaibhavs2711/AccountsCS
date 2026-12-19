const fs = require('fs');
const path = require('path');
const express = require('express');
const wppconnect = require('@wppconnect-team/wppconnect');

// Load environment variables from parent ../.env if present
const envPath = path.resolve(__dirname, '..', '.env');
if (fs.existsSync(envPath)) {
  const lines = fs.readFileSync(envPath, 'utf-8').split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#') || !line.includes('=')) continue;
    const idx = line.indexOf('=');
    const key = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim().replace(/^['"]|['"]$/g, '');
    if (key && !process.env[key]) {
      process.env[key] = val;
    }
  }
}

const PORT = parseInt(process.env.WPPCONNECT_PORT || '3001', 10);
const SECRET = process.env.WPPCONNECT_SECRET || 'cityscope-wpp-secret';
const FLASK_INTERNAL_URL = (process.env.FLASK_INTERNAL_URL || 'http://127.0.0.1:5000').replace(/\/$/, '');

let clientInstance = null;
let latestQrBase64 = '';
let connectionStatus = 'STARTING';

function formatChatId(number) {
  const trimmed = String(number || '').trim();
  if (trimmed.endsWith('@c.us') || trimmed.endsWith('@g.us')) {
    return trimmed;
  }
  const digits = trimmed.replace(/\D/g, '');
  return `${digits}@c.us`;
}

const app = express();
app.use(express.json());

// Simple QR code page so admin can scan from a browser at http://localhost:3001/qr
app.get('/qr', (req, res) => {
  if (connectionStatus === 'CONNECTED') {
    return res.send(`
      <html>
        <head><title>CityScope WhatsApp</title><meta http-equiv="refresh" content="10"></head>
        <body style="font-family:sans-serif;text-align:center;padding:40px;background:#f8fafc;">
          <h2 style="color:#16a34a;">✅ WhatsApp is Connected!</h2>
          <p>Session is active and ready to send &amp; receive leave notifications.</p>
        </body>
      </html>
    `);
  }
  if (!latestQrBase64) {
    return res.send(`
      <html>
        <head><title>CityScope WhatsApp QR</title><meta http-equiv="refresh" content="3"></head>
        <body style="font-family:sans-serif;text-align:center;padding:40px;background:#f8fafc;">
          <h2>⏳ Starting WhatsApp Session...</h2>
          <p>Status: <strong>${connectionStatus}</strong>. This page refreshes automatically.</p>
        </body>
      </html>
    `);
  }
  return res.send(`
    <html>
      <head><title>Scan WhatsApp QR — CityScope</title><meta http-equiv="refresh" content="5"></head>
      <body style="font-family:sans-serif;text-align:center;padding:40px;background:#f8fafc;">
        <h2>📱 Scan QR Code with WhatsApp</h2>
        <p>Open WhatsApp &rarr; Linked Devices &rarr; Link a Device</p>
        <img src="${latestQrBase64}" style="width:280px;height:280px;border:1px solid #cbd5e1;border-radius:12px;padding:12px;background:#fff;" />
        <p style="color:#64748b;font-size:13px;">Page refreshes every 5 seconds until connected.</p>
      </body>
    </html>
  `);
});

app.get('/status', (req, res) => {
  res.json({
    status: connectionStatus,
    connected: connectionStatus === 'CONNECTED' && clientInstance !== null,
  });
});

app.post('/send', async (req, res) => {
  if (req.headers['x-wpp-secret'] !== SECRET) {
    return res.status(401).json({ ok: false, error: 'Unauthorized' });
  }
  if (!clientInstance || connectionStatus !== 'CONNECTED') {
    return res.status(503).json({ ok: false, error: `WhatsApp not connected (${connectionStatus})` });
  }

  const { to, message } = req.body || {};
  if (!to || !message) {
    return res.status(400).json({ ok: false, error: 'Missing "to" or "message"' });
  }

  try {
    const chatId = formatChatId(to);
    await clientInstance.sendText(chatId, message);
    return res.json({ ok: true });
  } catch (err) {
    console.error('[WPPConnect] Send failed:', err.message || err);
    return res.status(500).json({ ok: false, error: String(err.message || err) });
  }
});

app.listen(PORT, '127.0.0.1', () => {
  console.log(`[WPPConnect] HTTP server listening on http://127.0.0.1:${PORT}`);
  console.log(`[WPPConnect] Open http://localhost:${PORT}/qr in browser to scan QR if needed.`);
});

async function startWhatsApp() {
  try {
    const client = await wppconnect.create({
      session: 'cityscope-whatsapp',
      folderNameToken: path.join(__dirname, 'tokens'),
      headless: true,
      autoClose: 0,
      logQR: true,
      browserArgs: ['--no-sandbox', '--disable-setuid-sandbox'],
      catchQR: (base64Qr) => {
        latestQrBase64 = base64Qr;
        connectionStatus = 'QR_READY';
        console.log(`[WPPConnect] QR code updated — scan at http://localhost:${PORT}/qr`);
      },
      statusFind: (statusSession) => {
        console.log('[WPPConnect] Session status:', statusSession);
        if (['isLogged', 'inChat', 'qrReadSuccess'].includes(statusSession)) {
          connectionStatus = 'CONNECTED';
          latestQrBase64 = '';
        } else if (['notLogged', 'desconnectedMobile', 'browserClose'].includes(statusSession)) {
          connectionStatus = 'DISCONNECTED';
        }
      },
    });

    clientInstance = client;
    connectionStatus = 'CONNECTED';
    latestQrBase64 = '';
    console.log('[WPPConnect] Client ready!');

    client.onStateChange((state) => {
      console.log('[WPPConnect] State changed:', state);
      if (state === 'CONNECTED') {
        connectionStatus = 'CONNECTED';
      } else if (state === 'CONFLICT') {
        client.useHere();
      } else if (['UNPAIRED', 'UNLAUNCHED'].includes(state)) {
        connectionStatus = 'DISCONNECTED';
      }
    });

    client.onMessage(async (msg) => {
      try {
        if (!msg || msg.fromMe || msg.isGroupMsg) return;
        const text = (msg.body || '').trim();
        if (!text) return;

        let resolvedFrom = msg.from || '';
        if (!resolvedFrom.endsWith('@c.us')) {
          try {
            const lidInfo = await client.getPnLidEntry(resolvedFrom);
            const pn = lidInfo && lidInfo.phoneNumber;
            if (pn) {
              resolvedFrom = typeof pn === 'string' ? pn : (pn._serialized || pn.user || resolvedFrom);
            }
          } catch (lidErr) {
            console.warn('[WPPConnect] LID lookup failed:', lidErr.message || lidErr);
          }
        }

        console.log('[WPPConnect] Incoming message:', { rawFrom: msg.from, resolvedFrom, text });

        const resp = await fetch(`${FLASK_INTERNAL_URL}/internal/whatsapp-reply`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-WPP-Secret': SECRET,
          },
          body: JSON.stringify({
            from: resolvedFrom,
            raw_from: msg.from,
            text,
          }),
        });

        const data = await resp.json().catch(() => ({}));
        console.log('[WPPConnect] Flask reply response:', resp.status, data);
        if (resp.ok && data && data.reply) {
          await client.sendText(msg.from, data.reply);
        }
      } catch (err) {
        console.error('[WPPConnect] Error forwarding reply to Flask:', err.message || err);
      }
    });
  } catch (err) {
    console.error('[WPPConnect] Failed to initialize:', err);
    connectionStatus = 'ERROR';
    setTimeout(startWhatsApp, 15000);
  }
}

startWhatsApp();
