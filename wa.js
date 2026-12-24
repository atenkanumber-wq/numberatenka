/**
 * Modul WA Checker — membungkus Baileys (WhatsApp Web API).
 * Menangani: koneksi, QR code, pairing code, cek status, dan disconnect.
 */
const path = require('path');
const fs = require('fs');
const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    Browsers,
    fetchLatestBaileysVersion,
    makeCacheableSignalKeyStore,
} = require('@whiskeysockets/baileys');

const SESSION_DIR = path.join(__dirname, 'session');

// Logger senyap agar log bot tetap bersih.
const silentLogger = {
    level: 'silent',
    child: () => silentLogger,
    trace() {}, debug() {}, info() {}, warn() {}, error() {}, fatal() {},
};

class WAChecker {
    constructor() {
        this.sock = null;
        this.state = 'idle'; // idle | connecting | connected | disconnected
        this.phoneNumber = null;
        this.onEvent = null; // callback (event, data) => {}
    }

    _emit(event, data) {
        if (this.onEvent) this.onEvent(event, data);
    }

    /**
     * Hubungkan ke WhatsApp.
     * @param {object} opts { phoneNumber?, chatId }
     */
    async connect(opts = {}) {
        const { phoneNumber, chatId } = opts;

        if (this.sock && this.state === 'connected') {
            this._emit('already_connected', { chatId });
            return;
        }
        if (this.sock && this.state === 'connecting') {
            this._emit('busy', { chatId });
            return;
        }
        if (this.sock) {
            try { this.sock.end(new Error('reconnect')); } catch (e) { /* abaikan */ }
            this.sock = null;
        }

        this.state = 'connecting';
        this.phoneNumber = phoneNumber || null;

        const { state, saveCreds } = await useMultiFileAuthState(SESSION_DIR);
        const { version } = await fetchLatestBaileysVersion();

        const sock = makeWASocket({
            version,
            auth: {
                creds: state.creds,
                keys: makeCacheableSignalKeyStore(state.keys, silentLogger),
            },
            browser: Browsers.appropriate('Chrome'),
            printQRInTerminal: false,
            syncFullHistory: false,
            markOnlineOnConnect: false,
            logger: silentLogger,
        });
        this.sock = sock;

        sock.ev.on('creds.update', saveCreds);

        sock.ev.on('connection.update', async (update) => {
            const { connection, lastDisconnect, qr } = update;

            if (qr) {
                this._emit('qr', { qr, chatId });
            }

            if (connection === 'open') {
                this.state = 'connected';
                this.phoneNumber =
                    (sock.user && sock.user.id && sock.user.id.split(':')[0]) ||
                    this.phoneNumber;
                this._emit('connected', { chatId, phone: this.phoneNumber });
            }

            if (connection === 'close') {
                const statusCode = lastDisconnect && lastDisconnect.error &&
                    lastDisconnect.error.output && lastDisconnect.error.output.statusCode;
                const reason = (lastDisconnect && lastDisconnect.error &&
                    lastDisconnect.error.message) || 'unknown';
                this.state = 'disconnected';
                this.sock = null;

                if (statusCode === DisconnectReason.loggedOut) {
                    this._emit('logged_out', { chatId });
                } else {
                    this._emit('closed', { chatId, reason, code: statusCode });
                }
            }
        });

        // Jika nomor diberikan, minta pairing code (8 digit) sebagai alternatif QR.
        if (phoneNumber) {
            setTimeout(async () => {
                try {
                    const code = await sock.requestPairingCode(phoneNumber);
                    this._emit('pairing_code', { code, chatId });
                } catch (e) {
                    this._emit('pairing_error', { error: e.message, chatId });
                }
            }, 3000);
        }
    }

    getStatus() {
        return {
            state: this.state,
            phone: this.phoneNumber,
        };
    }

    async disconnect() {
        if (this.sock) {
            try { await this.sock.logout(); } catch (e) { /* abaikan */ }
        }
        this.sock = null;
        this.state = 'disconnected';
        this.phoneNumber = null;

        if (fs.existsSync(SESSION_DIR)) {
            try { fs.rmSync(SESSION_DIR, { recursive: true, force: true }); } catch (e) { /* abaikan */ }
        }
    }
}

module.exports = new WAChecker();
