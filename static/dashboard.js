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
        const fromQuery = params.get('token');
        if (fromQuery) {
            localStorage.setItem('webAdminToken', fromQuery);
            params.delete('token');
            const qs = params.toString();
            const next = window.location.pathname + (qs ? `?${qs}` : '') + window.location.hash;
            history.replaceState(null, '', next);
        }
    } catch (_) { /* ignore storage/URL errors */ }
    return (
        localStorage.getItem('webAdminToken')
        || sessionStorage.getItem('webAdminToken')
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
            throw new Error('Нужен WEB_ADMIN_TOKEN (сохраните ?token=... или localStorage.webAdminToken)');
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
                <td><button type="button" class="btn btn-secondary">Сбросить</button></td>
            `;
            tr.querySelector('button').addEventListener('click', () => resetAccount(acc.session));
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

async function resetAllAccounts() {
    if (!confirm('Сбросить ВСЕ аккаунты в активное состояние? Это снимет блокировки и cooldown.')) return;
    try {
        const result = await callApi('accounts/reset', 'POST');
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
        if (result.ok) showAlert('success', result.message); else showAlert('danger', result.error || 'Ошибка');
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
        summary += `Найдено: ${result.found}, добавлено в config.json: ${result.added}\n`;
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
        loadConfigData();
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

async function createSession(btn) {
    const name = document.getElementById('newSessionName').value.trim();
    if (!name) { showAlert('danger', 'Введите имя сессии'); return; }
    if (!/^[a-zA-Z0-9_-]+$/.test(name)) { showAlert('danger', 'Имя сессии: только буквы, цифры, _ и -'); return; }
    setButtonLoading(btn, true);
    showAlert('warning', `Создание сессии "${name}" запущено в консоли сервера. Введите номер телефона и код в терминале, где запущен web_manager.py.`);
    try {
        const result = await callApi('sessions/create', 'POST', { name });
        showAlert('success', result.message || `Сессия ${name} создана. Проверьте консоль сервера.`);
        loadSessions();
    } catch (error) {
        showAlert('danger', error.message);
    } finally {
        setButtonLoading(btn, false);
    }
}

// --- Pipeline ---
function esc(s) { const d = document.createElement('div'); d.textContent = String(s ?? ''); return d.innerHTML; }
async function loadPipeline(btn) {
    if (btn) setButtonLoading(btn, true);
    try {
        const [cands, reg, queue, results] = await Promise.all([
            callApi('pipeline/candidates', 'GET'),
            callApi('pipeline/registry', 'GET'),
            callApi('pipeline/queue', 'GET'),
            callApi('pipeline/results?limit=30', 'GET'),
        ]);
        document.getElementById('pipelineCandidates').innerHTML = (cands.candidates || []).map(c =>
            `<div><b>${esc(c.title || c.chat_id)}</b> [${esc(c.status)}] источник: ${esc(c.source)} | проверено: ${esc(new Date((c.checked_at||0)*1000).toLocaleString())} | ${esc(c.relevance_basis || '')}</div>`
        ).join('') || '(пусто)';
        document.getElementById('pipelineRegistry').innerHTML =
            (reg.accounts || []).map(a =>
                `<div>аккаунт <b>${esc(a.session_name)}</b>: согласие=${esc(a.owner_consent ? 'да' : 'НЕТ')}, активен=${esc(a.is_active ? 'да' : 'НЕТ')}</div>`
            ).join('') +
            (reg.permissions || []).map(p =>
                `<div>разрешение: чат ${esc(p.chat_id)} → ${esc(p.account_session)}, частота ${esc(p.frequency_per_day)}/сут, статус ${esc(p.status)}</div>`
            ).join('') || '(пусто)';
        document.getElementById('pipelineQueue').innerHTML = (queue.tasks || []).map(t =>
            `<div>${esc(t.id)}: чат ${esc(t.chat_id)} ← ${esc(t.account_session)} [${esc(t.status)}] ${esc(t.block_reason || t.last_error || '')}</div>`
        ).join('') || '(пусто)';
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
