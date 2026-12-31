// --- Utility ---
let alertTimer;
function showAlert(type, message) {
    clearTimeout(alertTimer);
    document.querySelectorAll('.alert').forEach(alert => { alert.style.display = ''; });
    const el = document.getElementById(`alert${type.charAt(0).toUpperCase() + type.slice(1)}`);
    el.textContent = message;
    el.style.display = 'block';
    alertTimer = setTimeout(() => { el.style.display = ''; }, 6000);
}

function setButtonLoading(btn, loading) {
    const spinner = btn.querySelector('.spinner');
    if (loading) {
        btn.classList.add('loading');
        btn.disabled = true;
        if (spinner) spinner.classList.remove('hidden');
    } else {
        btn.classList.remove('loading');
        btn.disabled = false;
        if (spinner) spinner.classList.add('hidden');
    }
}

function getAdminToken() {
    try {
        const params = new URLSearchParams(window.location.search);
        if (params.has('token')) {
            // Не храним токен в URL/истории браузера — переносим в sessionStorage и чистим адресную строку.
            const fromQuery = params.get('token');
            if (fromQuery) sessionStorage.setItem('webAdminToken', fromQuery);
            params.delete('token');
            const qs = params.toString();
            const next = window.location.pathname + (qs ? `?${qs}` : '') + window.location.hash;
            history.replaceState(null, '', next);
        }
    } catch (_) { /* ignore storage/URL errors */ }
    return (
        sessionStorage.getItem('webAdminToken')
        || localStorage.getItem('webAdminToken')
        || ''
    ).trim();
}

async function callApi(endpoint, method = 'GET', body = null) {
    const headers = {'Content-Type': 'application/json'};
    const token = getAdminToken();
    if (token) headers['X-API-Key'] = token;
    const response = await fetch(`/api/${endpoint}`, {
        method: method,
        headers,
        body: body ? JSON.stringify(body) : null
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
        if (response.status === 401) {
            throw new Error('Нужен WEB_ADMIN_TOKEN (укажите в sessionStorage.webAdminToken)');
        }
        throw new Error(data?.error || `Ошибка запроса (HTTP ${response.status}).`);
    }
    if (data === null) throw new Error('Сервер вернул некорректный ответ.');
    return data;
}

// --- Tab switching ---
const tabList = document.getElementById('mainTabs');
const tabs = Array.from(tabList.querySelectorAll('[role="tab"]'));
const compactNavigation = matchMedia('(max-width: 800px)');
const tabLoaders = { config: loadConfigData, accounts: loadAccounts, master: loadMasterStats, logs: loadLogs, sessions: loadSessions, pipeline: loadPipeline };

function updateTabOrientation() {
    tabList.setAttribute('aria-orientation', compactNavigation.matches ? 'horizontal' : 'vertical');
}

function activateTab(tab, { updateUrl = true } = {}) {
    if (tab.getAttribute('aria-selected') === 'true') return;
    tabs.forEach(item => {
        const isSelected = item === tab;
        item.classList.toggle('active', isSelected);
        item.setAttribute('aria-selected', String(isSelected));
        item.tabIndex = isSelected ? 0 : -1;
        document.getElementById(item.getAttribute('aria-controls')).classList.toggle('active', isSelected);
    });
    document.getElementById('currentSection').textContent = tab.textContent.trim();
    if (updateUrl) history.replaceState(null, '', `#${tab.dataset.tab}`);
    tabLoaders[tab.dataset.tab]?.();
}

updateTabOrientation();
compactNavigation.addEventListener('change', updateTabOrientation);
tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => activateTab(tab));
    tab.addEventListener('keydown', event => {
        const previous = compactNavigation.matches ? 'ArrowLeft' : 'ArrowUp';
        const next = compactNavigation.matches ? 'ArrowRight' : 'ArrowDown';
        const destinations = {
            [previous]: (index - 1 + tabs.length) % tabs.length,
            [next]: (index + 1) % tabs.length,
            Home: 0,
            End: tabs.length - 1,
        };
        const destination = destinations[event.key];
        if (!Number.isInteger(destination)) return;
        event.preventDefault();
        tabs[destination].focus();
        activateTab(tabs[destination]);
    });
});

function openTabFromHash() {
    const name = window.location.hash.slice(1) || 'overview';
    const tab = tabs.find(item => item.dataset.tab === name);
    if (tab) activateTab(tab, { updateUrl: false });
}

document.querySelectorAll('[data-open-tab]').forEach(link => {
    link.addEventListener('click', event => {
        if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
        const tab = tabs.find(item => item.dataset.tab === link.dataset.openTab);
        event.preventDefault();
        activateTab(tab);
        document.getElementById(tab.getAttribute('aria-controls')).focus();
    });
});
window.addEventListener('hashchange', openTabFromHash);
document.getElementById('refreshStatus').addEventListener('click', checkStatus);

// --- Status ---
let statusBusy = false;
async function checkStatus() {
    if (statusBusy) return;
    statusBusy = true;
    const refresh = document.getElementById('refreshStatus');
    refresh.disabled = true;
    try {
        const status = await callApi('status');
        const isRunning = status.isRunning;
        const statusEl = document.getElementById('botStatus');
        statusEl.textContent = isRunning ? 'Работает' : 'Остановлен';
        statusEl.className = isRunning ? 'status-box running' : 'status-box stopped';
        document.getElementById('pidDisplay').textContent = status.pid || '—';
        document.getElementById('activeAccountsCount').textContent = status.activeAccountsCount || 0;
        document.getElementById('totalAccountsCount').textContent = status.accountsCount || 0;
        document.getElementById('masterAccountDisplay').textContent = status.masterAccount || 'не найден';

        const btnStop = document.getElementById('btnStop');
        if (isRunning) {
            btnStop.classList.remove('hidden');
        } else {
            btnStop.classList.add('hidden');
        }
    } catch (error) {
        console.error('Ошибка статуса:', error);
        const statusEl = document.getElementById('botStatus');
        const wasUnavailable = statusEl.classList.contains('unavailable');
        statusEl.textContent = 'Статус недоступен';
        statusEl.className = 'status-box unavailable';
        const msg = (error && error.message) ? String(error.message) : 'Статус недоступен';
        if (!wasUnavailable || document.activeElement === refresh) showAlert('danger', msg);
    } finally {
        statusBusy = false;
        refresh.disabled = false;
    }
}

// --- Config ---
const configForm = document.getElementById('configForm');
const configFields = document.getElementById('configFields');
const configStatus = document.getElementById('configStatus');
const snapshotOutput = document.getElementById('configOutput');
const saveConfigButton = document.getElementById('btnSaveConfig');
const reloadConfigButton = document.getElementById('btnReloadConfig');
let savedForm = null;
let configBusy = false;

function readConfigForm() {
    return {
        main_message: document.getElementById('mainMessage').value,
        interval_hours: document.getElementById('intervalHours').valueAsNumber,
        media_filename: document.getElementById('mediaFilename').value || null,
        chat_ids: document.getElementById('chatIds').value,
        stealth_mode: document.getElementById('stealthMode').checked,
        pause_between_messages: document.getElementById('pauseBetween').valueAsNumber,
    };
}

function configIsDirty() {
    return savedForm !== null && JSON.stringify(readConfigForm()) !== savedForm;
}

function setConfigStatus(state, message) {
    configStatus.dataset.state = state;
    configStatus.textContent = message;
}

function updateConfigControls() {
    configFields.disabled = configBusy || savedForm === null;
    saveConfigButton.disabled = configBusy || !configIsDirty();
    reloadConfigButton.disabled = configBusy;
}

async function loadConfigData({ discard = false } = {}) {
    if (configBusy || (configIsDirty() && !discard)) return;
    configBusy = true;
    setButtonLoading(reloadConfigButton, true);
    setConfigStatus('busy', 'Загрузка настроек…');
    updateConfigControls();
    try {
        const config = await callApi('config');
        snapshotOutput.textContent = JSON.stringify(config, null, 2);
        document.getElementById('mainMessage').value = config.main_message || '';
        document.getElementById('intervalHours').value = config.interval_hours ?? 3;
        document.getElementById('mediaFilename').value = config.media_filename || '';
        document.getElementById('chatIds').value = Array.isArray(config.chat_ids) ? config.chat_ids.join(', ') : '';
        document.getElementById('stealthMode').checked = config.stealth_mode !== false;
        document.getElementById('pauseBetween').value = config.pause_between_messages ?? 1;
        savedForm = JSON.stringify(readConfigForm());
        setConfigStatus('saved', 'Настройки загружены');
    } catch (error) {
        setConfigStatus('error', `Не удалось загрузить настройки. ${error.message}`);
        if (savedForm === null) snapshotOutput.textContent = 'Конфигурация недоступна.';
    } finally {
        configBusy = false;
        setButtonLoading(reloadConfigButton, false);
        updateConfigControls();
    }
}

async function saveConfig(event) {
    event.preventDefault();
    if (configBusy || !configIsDirty()) return;
    const config = readConfigForm();
    configBusy = true;
    setButtonLoading(saveConfigButton, true);
    setConfigStatus('busy', 'Сохранение…');
    updateConfigControls();
    try {
        await callApi('config', 'POST', config);
        savedForm = JSON.stringify(config);
        setConfigStatus('saved', 'Изменения сохранены');
        try {
            snapshotOutput.textContent = JSON.stringify(await callApi('config'), null, 2);
        } catch {
            snapshotOutput.textContent = 'Файл сохранён. Чтобы посмотреть JSON, перечитайте файл.';
        }
    } catch (error) {
        setConfigStatus('error', `Не удалось сохранить. ${error.message}`);
    } finally {
        configBusy = false;
        setButtonLoading(saveConfigButton, false);
        updateConfigControls();
    }
}

configForm.addEventListener('input', () => {
    updateConfigControls();
    if (!configBusy) {
        const dirty = configIsDirty();
        setConfigStatus(dirty ? 'dirty' : 'saved', dirty ? 'Есть несохранённые изменения' : 'Нет несохранённых изменений');
    }
});
configForm.addEventListener('submit', saveConfig);
reloadConfigButton.addEventListener('click', () => {
    if (configIsDirty() && !confirm('Перечитать файл и сбросить несохранённые изменения?')) return;
    loadConfigData({ discard: true });
});

// --- Broadcast ---
// Live start is intentionally not offered from the UI (dry-run lock).
// Real send: cli.py / main.py with BROADCAST_LIVE=1 and explicit operator command.

async function stopBroadcast() {
    const btn = document.getElementById('btnStop');
    setButtonLoading(btn, true);
    try {
        const result = await callApi('broadcast/stop', 'POST');
        showAlert('success', result.message);
        checkStatus();
    } catch (error) {
        console.error('Ошибка остановки:', error);
        showAlert('danger', error.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

// --- Accounts ---
async function loadAccounts(btn) {
    if (btn) setButtonLoading(btn, true);
    try {
        const data = await callApi('accounts');
        const tbody = document.getElementById('accountsBody');
        const emptyEl = document.getElementById('accountsEmpty');
        tbody.innerHTML = '';
        if (!data.accounts || data.accounts.length === 0) {
            emptyEl.classList.remove('hidden');
            return;
        }
        emptyEl.classList.add('hidden');
        data.accounts.forEach(acc => {
            const tr = document.createElement('tr');
            const isMaster = acc.is_master;
            const roleBadge = isMaster ? '<span class="badge badge-master">Мастер</span>' : '<span class="badge">Рабочий</span>';
            const activeClass = acc.is_active ? 'badge-active' : 'badge-inactive';
            const activeText = acc.is_active ? 'Активно' : 'Заблокировано';
            const cooldownSec = acc.cooldown_remaining || 0;
            const cooldownHtml = cooldownSec > 0
                ? `<span class="badge badge-cooldown">${esc(cooldownSec)} с</span>`
                : '—';
            const safeName = esc(acc.name);
            const safeSession = esc(acc.session);
            tr.innerHTML = `
                <td>${safeName}</td>
                <td><code>${safeSession}</code></td>
                <td>${roleBadge}</td>
                <td><span class="badge ${activeClass}">${activeText}</span></td>
                <td>${esc(acc.daily_sent)} / ${esc(acc.daily_limit)}</td>
                <td>${esc(acc.failure_count)}</td>
                <td>${esc(acc.banned_chats_count)}</td>
                <td>${cooldownHtml}</td>
                <td>
                    <button type="button" class="btn btn-secondary" data-reset>Сбросить</button>
                    <button type="button" class="btn btn-danger" data-remove>Убрать из пула</button>
                </td>
            `;
            tr.querySelector('[data-reset]').addEventListener('click', () => resetAccount(acc.session));
            tr.querySelector('[data-remove]').addEventListener('click', () => removeAccount(acc.session));
            tbody.appendChild(tr);
        });
    } catch (error) {
        console.error('Ошибка аккаунтов:', error);
        showAlert('danger', 'Не удалось загрузить аккаунты');
    } finally {
        if (btn) setButtonLoading(btn, false);
    }
}

async function resetAccount(sessionName) {
    try {
        const result = await callApi('accounts/reset', 'POST', { session_name: sessionName });
        showAlert('success', result.message);
        loadAccounts();
        checkStatus();
    } catch (error) {
        showAlert('danger', error.message);
    }
}

async function removeAccount(sessionName) {
    if (!confirm(`Убрать аккаунт ${sessionName} из пула? Файл .session останется на диске.`)) return;
    try {
        const result = await callApi('accounts/remove', 'POST', { session_name: sessionName });
        showAlert('success', result.message);
        loadAccounts();
        loadSessions();
        checkStatus();
    } catch (error) {
        showAlert('danger', error.message);
    }
}

async function resetAllAccounts() {
    if (!confirm('Сбросить ВСЕ аккаунты в активное состояние? Это снимет блокировки и cooldown.')) return;
    try {
        const result = await callApi('accounts/reset', 'POST', { all: true });
        showAlert('success', result.message);
        loadAccounts();
        checkStatus();
    } catch (error) {
        showAlert('danger', error.message);
    }
}

// --- Master ---
async function loadMasterStats() {
    try {
        const data = await callApi('master/stats');
        const m = data.master;
        let html = '';
        if (m) {
            html = `Мастер: ${m.name} (${m.session})\n`;
            html += `Рабочих аккаунтов: ${data.workers_count}\n`;
            if (data.workers && data.workers.length > 0) {
                html += '\nРабочие аккаунты:\n';
                data.workers.filter(w => !w.is_master).forEach(w => {
                    html += `  • ${w.name} (${w.session}) — ${w.daily_sent}/${w.daily_limit} ${w.is_active ? '✅' : '❌'}\n`;
                });
            }
        } else {
            html = 'Мастер не найден в пуле.\n';
            html += 'Проверьте, что master_session в config.json совпадает с именем .session файла.';
        }
        document.getElementById('masterStats').textContent = html;
    } catch (error) {
        document.getElementById('masterStats').textContent = 'Ошибка загрузки статистики мастера';
    }
}

async function masterJoinChats(btn) {
    const resultEl = document.getElementById('masterResult');
    setButtonLoading(btn, true);
    resultEl.classList.remove('hidden');
    resultEl.textContent = 'Мастер вступает в чаты, подождите...';
    try {
        const result = await callApi('master/join_chats', 'POST');
        resultEl.textContent = `${result.message}\n\n${JSON.stringify(result.results, null, 2)}`;
        showAlert(result.ok ? 'success' : 'warning', result.message);
        loadMasterStats();
    } catch (error) {
        resultEl.textContent = `Ошибка: ${error.message}`;
        showAlert('danger', error.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

async function masterInviteWorkers(btn) {
    const chatId = document.getElementById('masterInviteChatId').value.trim();
    if (!chatId) { showAlert('danger', 'Укажите Chat ID'); return; }
    const resultEl = document.getElementById('masterResult');
    setButtonLoading(btn, true);
    resultEl.classList.remove('hidden');
    resultEl.textContent = 'Мастер приглашает рабочих аккаунты, подождите...';
    try {
        const result = await callApi('master/invite_workers', 'POST', { chat_id: chatId });
        resultEl.textContent = `${result.message}\n\n${JSON.stringify(result.results, null, 2)}`;
        if (result.ok) showAlert('success', result.message);
        else showAlert('danger', result.message || result.error || 'Ошибка');
        loadMasterStats();
    } catch (error) {
        resultEl.textContent = `Ошибка: ${error.message}`;
        showAlert('danger', error.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

// --- Serbian Discovery ---
async function discoverSerbian(btn) {
    const limitField = document.getElementById('serbianLimit');
    if (!limitField.reportValidity()) return;
    const limit = limitField.valueAsNumber || 8;
    const joinAccounts = document.getElementById('serbianJoinAccounts').checked;
    if (joinAccounts && !confirm('Присоединить все аккаунты к найденным чатам? Это может затронуть много сессий.')) {
        return;
    }
    const resultEl = document.getElementById('serbianResult');
    setButtonLoading(btn, true);
    resultEl.classList.remove('hidden');
    resultEl.textContent = 'Поиск сербских чатов, подождите...';
    try {
        const result = await callApi('discover/serbian', 'POST', { limit_per_keyword: limit, join_accounts: joinAccounts });
        let summary = `${result.message}\n\n`;
        summary += `Найдено: ${result.found}, новых кандидатов (data/candidates.json): ${result.added}\n`;
        if (result.skipped_without_consent && result.skipped_without_consent.length > 0) {
            summary += `Пропущены без согласия владельца: ${result.skipped_without_consent.join(', ')}\n`;
        }
        if (result.joined && Object.keys(result.joined).length > 0) {
            summary += '\nПрисоединение аккаунтов:\n';
            for (const [key, val] of Object.entries(result.joined)) {
                summary += `  ${key}: ${val ? 'присоединён' : 'не присоединён'}\n`;
            }
        }
        if (result.chats && result.chats.length > 0) {
            summary += '\nНайденные чаты:\n';
            result.chats.forEach(c => {
                summary += `  • ${c.title} (ID: ${c.chat_id}${c.username ? ', @'+c.username : ''})\n`;
            });
        }
        resultEl.textContent = summary;
        showAlert('success', result.message);
        loadPipeline();
    } catch (error) {
        resultEl.textContent = `Ошибка: ${error.message}`;
        showAlert('danger', error.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

// --- Logs ---
async function loadLogs(btn) {
    const field = document.getElementById('logLines');
    if (btn && !field.reportValidity()) return;
    if (btn) setButtonLoading(btn, true);
    const lines = field.validity.valid ? field.valueAsNumber || 100 : 100;
    try {
        const data = await callApi(`logs?lines=${lines}`);
        const output = document.getElementById('logsOutput');
        if (!data.logs || data.logs.length === 0) {
            output.textContent = 'Лог-файл пуст или не найден.';
            return;
        }
        output.innerHTML = data.logs.map(line => {
            let cls = 'log-line';
            if (line.includes('ERROR') || line.includes('❌') || line.includes('🔴')) cls += ' log-error';
            else if (line.includes('WARNING') || line.includes('⚠️') || line.includes('🟡')) cls += ' log-warn';
            else if (line.includes('INFO') || line.includes('✅') || line.includes('🟢')) cls += ' log-info';
            else if (line.includes('DEBUG') || line.includes('🔵')) cls += ' log-debug';
            return `<div class="${cls}">${escapeHtml(line)}</div>`;
        }).join('');
        output.scrollTop = output.scrollHeight;
    } catch (error) {
        document.getElementById('logsOutput').textContent = `Ошибка: ${error.message}`;
    } finally {
        if (btn) setButtonLoading(btn, false);
    }
}

function escapeHtml(text) {
    return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// --- Sessions ---
async function loadSessions(btn) {
    if (btn) setButtonLoading(btn, true);
    try {
        const data = await callApi('sessions/list');
        const tbody = document.getElementById('sessionsBody');
        const emptyEl = document.getElementById('sessionsEmpty');
        tbody.innerHTML = '';
        if (!data.sessions || data.sessions.length === 0) {
            emptyEl.classList.remove('hidden');
            return;
        }
        emptyEl.classList.add('hidden');
        data.sessions.forEach(sess => {
            const tr = document.createElement('tr');
            const inPool = sess.in_pool ? '<span class="badge badge-active">Да</span>' : '<span class="badge">Нет</span>';
            const safeName = esc(sess.filename);
            tr.innerHTML = `
                <td><code>${safeName}</code></td>
                <td>${formatBytes(sess.size)}</td>
                <td>${new Date(sess.mtime * 1000).toLocaleString()}</td>
                <td>${inPool}</td>
                <td>
                    ${!sess.in_pool ? '<button type="button" class="btn btn-secondary" data-add>Добавить в пул</button>' : ''}
                    <button type="button" class="btn btn-danger" data-delete ${sess.in_pool ? 'disabled title="Сначала удалите из пула"' : ''}>Удалить</button>
                </td>
            `;
            tr.querySelector('[data-add]')?.addEventListener('click', () => addSessionToPool(sess.filename));
            tr.querySelector('[data-delete]').addEventListener('click', () => deleteSession(sess.filename));
            tbody.appendChild(tr);
        });
    } catch (error) {
        console.error('Ошибка сессий:', error);
        showAlert('danger', (error && error.message) ? String(error.message) : 'Не удалось загрузить сессии');
    } finally {
        if (btn) setButtonLoading(btn, false);
    }
}

function formatBytes(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024*1024) return (bytes/1024).toFixed(1) + ' KB';
    return (bytes/1024/1024).toFixed(2) + ' MB';
}

async function addSessionToPool(filename) {
    try {
        const result = await callApi('sessions/add', 'POST', { filename });
        showAlert('success', result.message);
        loadSessions();
        loadAccounts();
    } catch (error) {
        showAlert('danger', error.message);
    }
}

async function deleteSession(filename) {
    if (!confirm(`Удалить файл сессии ${filename}? Это действие необратимо.`)) return;
    try {
        const result = await callApi(`sessions/delete`, 'POST', { filename });
        showAlert('success', result.message);
        loadSessions();
    } catch (error) {
        showAlert('danger', error.message);
    }
}

let pendingLoginSession = '';

async function createSession(btn) {
    const name = document.getElementById('newSessionName').value.trim();
    const phone = document.getElementById('newSessionPhone').value.trim();
    if (!name) { showAlert('danger', 'Введите имя сессии'); return; }
    if (!/^[a-zA-Z0-9_-]+$/.test(name)) { showAlert('danger', 'Имя сессии: только буквы, цифры, _ и -'); return; }
    if (!phone) { showAlert('danger', `Введите номер телефона или запустите в терминале: python scripts/login.py ${name} <phone>`); return; }
    setButtonLoading(btn, true);
    try {
        const result = await callApi('sessions/create', 'POST', { name, phone });
        pendingLoginSession = name;
        document.getElementById('sessionStep2').classList.remove('hidden');
        document.getElementById('sessionVerifyPrompt').textContent = result.message || 'Введите код из Telegram.';
        document.getElementById('newSessionCode').value = '';
        document.getElementById('newSessionPassword').value = '';
        showAlert('success', result.message || 'Код подтверждения отправлен.');
    } catch (error) {
        showAlert('danger', error.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

async function verifySessionLogin(btn) {
    const name = pendingLoginSession || document.getElementById('newSessionName').value.trim();
    const code = document.getElementById('newSessionCode').value.trim();
    const password = document.getElementById('newSessionPassword').value;
    if (!name) { showAlert('danger', 'Сначала запросите код для сессии.'); return; }
    setButtonLoading(btn, true);
    try {
        const result = await callApi('sessions/login/verify', 'POST', { name, code, password });
        if (result.needs_password) {
            document.getElementById('sessionVerifyPrompt').textContent = result.message || 'Введите пароль 2FA.';
            showAlert('warning', result.message || 'Требуется пароль 2FA.');
            return;
        }
        showAlert('success', result.message || `Сессия ${name} авторизована.`);
        pendingLoginSession = '';
        document.getElementById('sessionStep2').classList.add('hidden');
        document.getElementById('newSessionName').value = '';
        document.getElementById('newSessionPhone').value = '';
        document.getElementById('newSessionCode').value = '';
        document.getElementById('newSessionPassword').value = '';
        loadSessions();
    } catch (error) {
        showAlert('danger', error.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

async function cancelSessionLogin() {
    const name = pendingLoginSession || document.getElementById('newSessionName').value.trim();
    if (name) {
        try { await callApi('sessions/login/cancel', 'POST', { name }); } catch (_) { /* ignore */ }
    }
    pendingLoginSession = '';
    document.getElementById('sessionStep2').classList.add('hidden');
    document.getElementById('newSessionCode').value = '';
    document.getElementById('newSessionPassword').value = '';
    showAlert('warning', 'Авторизация сессии отменена.');
}

// --- Pipeline ---
function esc(s) { const d = document.createElement('div'); d.textContent = String(s ?? ''); return d.innerHTML; }

let editingCampaignId = null;
let pipelineCampaignsCache = [];

function todaySlot() {
    const d = new Date();
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function ensureQueueSlotValue() {
    const slotInput = document.getElementById('queueSlot');
    if (slotInput && !slotInput.value.trim()) slotInput.value = todaySlot();
}

function parseAssignmentsText(raw) {
    const out = {};
    (raw || '').split('\n').forEach(line => {
        const trimmed = line.trim();
        if (!trimmed) return;
        const eq = trimmed.indexOf('=');
        const colon = trimmed.indexOf(':');
        const sep = eq >= 0 ? eq : colon;
        if (sep <= 0) throw new Error(`Неверный формат назначения: "${trimmed}". Используйте chat_id=session.`);
        const key = trimmed.slice(0, sep).trim();
        const val = trimmed.slice(sep + 1).trim();
        if (!key || !val) throw new Error(`Пустой ключ или сессия в строке: "${trimmed}".`);
        out[key] = val;
    });
    return out;
}

function formatAssignmentsText(obj) {
    return Object.entries(obj || {}).map(([k, v]) => `${k}=${v}`).join('\n');
}

function campaignStatusBadge(status) {
    if (status === 'approved') return 'badge-active';
    if (status === 'needs_reapproval' || status === 'paused') return 'badge-cooldown';
    if (status === 'rejected') return 'badge-inactive';
    return '';
}

function renderCampaigns(campaigns) {
    pipelineCampaignsCache = campaigns || [];
    const el = document.getElementById('pipelineCampaigns');
    el.innerHTML = '';
    if (!pipelineCampaignsCache.length) {
        el.textContent = '(пусто)';
        return;
    }
    pipelineCampaignsCache.forEach(c => {
        const row = document.createElement('div');
        const badgeCls = campaignStatusBadge(c.status);
        const mediaText = c.media_filename ? ` | медиа: ${esc(c.media_filename)}` : '';
        row.innerHTML = `
            <div><b>${esc(c.title)}</b> <span class="badge ${badgeCls}">${esc(c.status)}</span></div>
            <div class="item-meta">ID: <code>${esc(c.id)}</code> | чатов: ${esc((c.chat_ids || []).length)}${mediaText}</div>
            <div class="item-actions">
                <button type="button" class="btn btn-secondary" data-preview>Предпросмотр</button>
                <button type="button" class="btn btn-secondary" data-edit>Редактировать</button>
                ${c.status !== 'approved' ? '<button type="button" class="btn btn-primary" data-approve>Утвердить</button>' : ''}
                ${c.status === 'approved' ? '<button type="button" class="btn btn-warning" data-build-queue>В очередь</button>' : ''}
            </div>
            <pre class="code campaign-preview hidden"></pre>
        `;
        const previewEl = row.querySelector('.campaign-preview');
        row.querySelector('[data-preview]').addEventListener('click', () => {
            if (!previewEl.classList.contains('hidden')) {
                previewEl.classList.add('hidden');
                return;
            }
            const lines = [
                `Статус: ${c.status}`,
                `Чаты: ${(c.chat_ids || []).join(', ')}`,
                `Назначения: ${formatAssignmentsText(c.assignments) || '(не заданы)'}`,
                `Медиа: ${c.media_filename || '(нет)'}`,
                `Отпечаток: ${c.approved_fingerprint || '(не утверждена)'}`,
                '',
                'Текст:',
                c.text || '(пусто)',
            ];
            previewEl.textContent = lines.join('\n');
            previewEl.classList.remove('hidden');
        });
        row.querySelector('[data-edit]').addEventListener('click', () => startEditCampaign(c));
        row.querySelector('[data-approve]')?.addEventListener('click', () => approveCampaign(c.id));
        row.querySelector('[data-build-queue]')?.addEventListener('click', () => buildCampaignQueue(c.id));
        el.appendChild(row);
    });
}

function startEditCampaign(camp) {
    editingCampaignId = camp.id;
    document.getElementById('campTitle').value = camp.title || '';
    document.getElementById('campText').value = camp.text || '';
    document.getElementById('campMedia').value = camp.media_filename || '';
    document.getElementById('campChatIds').value = (camp.chat_ids || []).join(', ');
    document.getElementById('campAssignments').value = formatAssignmentsText(camp.assignments);
    document.getElementById('campSubmitBtn').textContent = 'Сохранить изменения';
    document.getElementById('campaignCancelEdit').hidden = false;
    document.getElementById('campTitle').focus();
}

function resetCampaignForm() {
    editingCampaignId = null;
    document.getElementById('campaignForm').reset();
    document.getElementById('campSubmitBtn').textContent = 'Создать кампанию';
    document.getElementById('campaignCancelEdit').hidden = true;
}

async function submitCampaignForm(event) {
    event.preventDefault();
    const title = document.getElementById('campTitle').value.trim();
    const text = document.getElementById('campText').value;
    const mediaRaw = document.getElementById('campMedia').value.trim();
    const chatIdsRaw = document.getElementById('campChatIds').value;
    const assignmentsRaw = document.getElementById('campAssignments').value;
    let assignments;
    try {
        assignments = parseAssignmentsText(assignmentsRaw);
    } catch (e) {
        showAlert('danger', e.message);
        return;
    }
    const chat_ids = chatIdsRaw.split(',').map(s => s.trim()).filter(Boolean);
    const payload = {
        title,
        text,
        chat_ids,
        assignments,
        media_filename: mediaRaw || null,
    };
    const btn = document.getElementById('campSubmitBtn');
    setButtonLoading(btn, true);
    try {
        if (editingCampaignId) {
            const res = await callApi(`pipeline/campaigns/${encodeURIComponent(editingCampaignId)}`, 'PATCH', payload);
            const st = res.campaign?.status;
            showAlert(st === 'needs_reapproval' ? 'warning' : 'success',
                st === 'needs_reapproval' ? 'Кампания обновлена и переведена на повторное утверждение.' : 'Кампания обновлена.');
        } else {
            await callApi('pipeline/campaigns', 'POST', payload);
            showAlert('success', 'Кампания создана (черновик).');
        }
        resetCampaignForm();
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

async function approveCampaign(id) {
    if (!confirm('Утвердить кампанию? Будет зафиксирован отпечаток текста, медиа, чатов и отправителей.')) return;
    try {
        await callApi(`pipeline/campaigns/${encodeURIComponent(id)}/approve`, 'POST', {});
        showAlert('success', 'Кампания утверждена.');
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function buildCampaignQueue(id) {
    ensureQueueSlotValue();
    const slot = document.getElementById('queueSlot').value.trim() || todaySlot();
    try {
        const res = await callApi('pipeline/queue/build', 'POST', { campaign_id: id, slot });
        showAlert('success', `Поставлено заданий в очередь: ${(res.tasks || []).length} (слот: ${slot}).`);
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function decideCandidate(id, decision) {
    let note = '';
    if (decision === 'rejected' || decision === 'needs_review') {
        const entered = prompt('Комментарий к решению (необязательно):', '');
        if (entered === null) return;
        note = entered;
    }
    try {
        await callApi(`pipeline/candidates/${encodeURIComponent(id)}/decision`, 'POST', { decision, note });
        showAlert('success', `Статус кандидата изменён: ${decision}`);
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function submitRegistryAccount(event) {
    event.preventDefault();
    const session_name = document.getElementById('regSession').value.trim();
    const owner_name = document.getElementById('regOwner').value.trim();
    const owner_consent = document.getElementById('regConsent').checked;
    const is_active = document.getElementById('regActive').checked;
    try {
        await callApi('pipeline/registry/accounts', 'POST', { session_name, owner_name, owner_consent, is_active });
        showAlert('success', `Аккаунт ${session_name} сохранён в реестре.`);
        event.target.reset();
        document.getElementById('regActive').checked = true;
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function toggleAccountConsent(acc) {
    try {
        await callApi('pipeline/registry/accounts', 'POST', {
            session_name: acc.session_name,
            owner_consent: !acc.owner_consent,
            is_active: acc.is_active,
        });
        showAlert('success', `Согласие для ${acc.session_name}: ${!acc.owner_consent ? 'выдано' : 'отозвано'}.`);
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function submitPermission(event) {
    event.preventDefault();
    const payload = {
        chat_id: document.getElementById('permChatId').value.trim(),
        account_session: document.getElementById('permSession').value.trim(),
        topic: document.getElementById('permTopic').value.trim(),
        frequency_per_day: document.getElementById('permFreq').valueAsNumber,
        admin_confirmation: document.getElementById('permConfirm').value.trim(),
    };
    try {
        await callApi('pipeline/permissions', 'POST', payload);
        showAlert('success', 'Разрешение сохранено.');
        event.target.reset();
        document.getElementById('permFreq').value = 1;
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function revokePermission(id) {
    if (!confirm('Отозвать это разрешение?')) return;
    try {
        await callApi(`pipeline/permissions/${encodeURIComponent(id)}/revoke`, 'POST', {});
        showAlert('warning', 'Разрешение отозвано.');
        loadPipeline();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function submitPauseForm(event) {
    event.preventDefault();
    const kind = document.getElementById('pauseKind').value;
    const key = document.getElementById('pauseKey').value.trim();
    const seconds = document.getElementById('pauseSeconds').valueAsNumber;
    try {
        await callApi('pipeline/pause', 'POST', { kind, key, seconds });
        showAlert('warning', `Пауза поставлена: ${kind}/${key} на ${seconds} с.`);
        loadPipeline();
        loadAccounts();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function clearPause(kind, key) {
    try {
        await callApi(`pipeline/pause/${encodeURIComponent(kind)}/${encodeURIComponent(key)}`, 'DELETE');
        showAlert('success', `Пауза снята: ${kind}/${key}`);
        loadPipeline();
        loadAccounts();
    } catch (e) {
        showAlert('danger', e.message);
    }
}

async function loadPipeline(btn) {
    if (btn) setButtonLoading(btn, true);
    ensureQueueSlotValue();
    try {
        const [cands, reg, camps, pausesData, queue, results] = await Promise.all([
            callApi('pipeline/candidates', 'GET'),
            callApi('pipeline/registry', 'GET'),
            callApi('pipeline/campaigns', 'GET'),
            callApi('pipeline/pauses', 'GET'),
            callApi('pipeline/queue', 'GET'),
            callApi('pipeline/results?limit=30', 'GET'),
        ]);

        // HALT indicator
        const haltBadge = document.getElementById('pipelineHaltBadge');
        const haltReason = document.getElementById('pipelineHaltReason');
        if (pausesData.halted) {
            haltBadge.textContent = 'HALT АКТИВЕН';
            haltBadge.className = 'badge badge-inactive';
            haltReason.textContent = pausesData.halt_reason ? `Причина: ${pausesData.halt_reason}` : 'Все отправки заблокированы.';
            haltReason.classList.remove('hidden');
        } else {
            haltBadge.textContent = 'HALT снят';
            haltBadge.className = 'badge badge-active';
            haltReason.classList.add('hidden');
        }

        // Campaigns
        renderCampaigns(camps.campaigns || []);

        // Candidates
        const candsEl = document.getElementById('pipelineCandidates');
        candsEl.innerHTML = '';
        const candList = cands.candidates || [];
        if (!candList.length) {
            candsEl.textContent = '(пусто)';
        } else {
            candList.forEach(c => {
                const row = document.createElement('div');
                const badgeCls = c.status === 'approved' ? 'badge-active' : c.status === 'rejected' ? 'badge-inactive' : c.status === 'needs_review' ? 'badge-cooldown' : '';
                row.innerHTML = `
                    <div><b>${esc(c.title || c.chat_id)}</b> <span class="badge ${badgeCls}">${esc(c.status)}</span></div>
                    <div class="item-meta">ID: ${esc(c.chat_id)}${c.username ? ' | @' + esc(c.username) : ''} | источник: ${esc(c.source)} | проверено: ${esc(new Date((c.checked_at||0)*1000).toLocaleString())}</div>
                    <div class="item-meta">${esc(c.relevance_basis || '')}${c.review_note ? ' | заметка: ' + esc(c.review_note) : ''}</div>
                    <div class="item-actions">
                        ${c.status !== 'approved' ? '<button type="button" class="btn btn-primary" data-dec="approved">Одобрить</button>' : ''}
                        ${c.status !== 'needs_review' ? '<button type="button" class="btn btn-warning" data-dec="needs_review">На проверку</button>' : ''}
                        ${c.status !== 'rejected' ? '<button type="button" class="btn btn-danger" data-dec="rejected">Отклонить</button>' : ''}
                    </div>
                `;
                row.querySelectorAll('[data-dec]').forEach(b => {
                    b.addEventListener('click', () => decideCandidate(c.id, b.dataset.dec));
                });
                candsEl.appendChild(row);
            });
        }

        // Registry & permissions
        const regEl = document.getElementById('pipelineRegistry');
        regEl.innerHTML = '';
        const regAccounts = reg.accounts || [];
        const regPerms = reg.permissions || [];
        if (!regAccounts.length && !regPerms.length) {
            regEl.textContent = '(пусто)';
        } else {
            regAccounts.forEach(a => {
                const row = document.createElement('div');
                row.innerHTML = `
                    <div>аккаунт <b>${esc(a.session_name)}</b> <span class="badge ${a.owner_consent ? 'badge-active' : 'badge-inactive'}">согласие: ${a.owner_consent ? 'да' : 'НЕТ'}</span> <span class="badge ${a.is_active ? 'badge-active' : 'badge-inactive'}">${a.is_active ? 'активен' : 'выкл'}</span></div>
                    <div class="item-meta">владелец: ${esc(a.owner_name || '—')} | SpamBot: ${esc(a.spambot_status || 'unchecked')}</div>
                    <div class="item-actions"><button type="button" class="btn btn-secondary" data-consent>${a.owner_consent ? 'Отозвать согласие' : 'Выдать согласие'}</button></div>
                `;
                row.querySelector('[data-consent]').addEventListener('click', () => toggleAccountConsent(a));
                regEl.appendChild(row);
            });
            regPerms.forEach(p => {
                const row = document.createElement('div');
                row.innerHTML = `
                    <div>разрешение: чат <b>${esc(p.chat_id)}</b> → <code>${esc(p.account_session)}</code> <span class="badge ${p.status === 'active' ? 'badge-active' : 'badge-inactive'}">${esc(p.status)}</span></div>
                    <div class="item-meta">частота: ${esc(p.frequency_per_day)}/сут | тема: ${esc(p.topic || '—')} | «Я не бот»: ${esc(p.human_check_status || 'not_required')}</div>
                    ${p.status === 'active' ? '<div class="item-actions"><button type="button" class="btn btn-danger" data-revoke>Отозвать</button></div>' : ''}
                `;
                row.querySelector('[data-revoke]')?.addEventListener('click', () => revokePermission(p.id));
                regEl.appendChild(row);
            });
        }

        // Pauses
        const pausesEl = document.getElementById('pipelinePauses');
        pausesEl.innerHTML = '';
        const pauseList = pausesData.pauses || [];
        if (!pauseList.length) {
            pausesEl.textContent = '(активных пауз нет)';
        } else {
            pauseList.forEach(p => {
                const row = document.createElement('div');
                row.innerHTML = `
                    <div><b>${esc(p.kind)}</b>: <code>${esc(p.key)}</code> <span class="badge badge-cooldown">${esc(p.remaining_seconds)} с</span></div>
                    <div class="item-actions"><button type="button" class="btn btn-secondary" data-unpause>Снять паузу</button></div>
                `;
                row.querySelector('[data-unpause]').addEventListener('click', () => clearPause(p.kind, p.key));
                pausesEl.appendChild(row);
            });
        }

        // Queue
        document.getElementById('pipelineQueue').innerHTML = (queue.tasks || []).map(t =>
            `<div><b>${esc(t.id)}</b>: чат ${esc(t.chat_id)} ← ${esc(t.account_session)} <span class="badge">${esc(t.status)}</span> ${esc(t.block_reason || t.last_error || '')}</div>`
        ).join('') || '(пусто)';

        // Results
        document.getElementById('pipelineResults').innerHTML = (results.events || []).slice().reverse().map(e =>
            `<div>${esc(new Date(e.ts*1000).toLocaleString())} — <b>${esc(e.event)}</b> ${esc(e.reason || '')} ${esc(e.chat_id || '')}</div>`
        ).join('') || '(пусто)';
    } catch (error) {
        showAlert('danger', 'Конвейер: ' + error.message);
    } finally {
        if (btn) setButtonLoading(btn, false);
    }
}
async function pipelineHalt() {
    const reason = prompt('Причина аварийной остановки:', 'требует разбора');
    if (reason === null) return;
    try { await callApi('pipeline/halt', 'POST', { reason }); showAlert('warning', 'HALT включён'); loadPipeline(); }
    catch (e) { showAlert('danger', e.message); }
}
async function pipelineResume() {
    try { await callApi('pipeline/resume', 'POST', {}); showAlert('success', 'HALT снят'); loadPipeline(); }
    catch (e) { showAlert('danger', e.message); }
}

// --- Init ---
getAdminToken();
openTabFromHash();
checkStatus();
setInterval(checkStatus, 30000);
