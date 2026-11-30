const { useState, useEffect, useMemo, useRef } = React;

/* ─── Utility: fetch with timeout ─── */
const fetchWithTimeout = async (resource, options = {}) => {
    const { timeout = 30000 } = options;
    const controller = new AbortController();
    const id = setTimeout(() => controller.abort(), timeout);
    try {
        const response = await fetch(resource, { ...options, signal: controller.signal });
        clearTimeout(id);
        return response;
    } catch (error) {
        clearTimeout(id);
        throw error;
    }
};

/* ─── Hook: debounce ─── */
function useDebounce(value, delay) {
    const [debouncedValue, setDebouncedValue] = useState(value);
    useEffect(() => {
        const handler = setTimeout(() => setDebouncedValue(value), delay);
        return () => clearTimeout(handler);
    }, [value, delay]);
    return debouncedValue;
}

/* ═══════════════════════════════════════════
   ACTION LOG CACHE & LOGOUT HELPERS
   ═══════════════════════════════════════════ */
const LOG_STORAGE_KEYS = ['orders', 'auth', 'system', 'blocked'];

const clearActionLogsStorage = () => {
    try {
        LOG_STORAGE_KEYS.forEach(tab => localStorage.removeItem(`drmt_logs_${tab}`));
        localStorage.removeItem('drmt_active_log_tab');
        localStorage.removeItem('drmt_action_log_open');
    } catch (e) {
        console.warn('Failed to clear log storage', e);
    }
};

/* ═══════════════════════════════════════════
   ROOT APP – auth gate
   ═══════════════════════════════════════════ */
function App() {
    const [user, setUser] = useState(null);
    const [loading, setLoading] = useState(true);

    useEffect(() => {
        fetchWithTimeout('/api/me', { timeout: 30000 })
            .then(res => {
                if (res.ok) return res.json();
                throw new Error('Not authenticated');
            })
            .then(data => setUser(data))
            .catch(() => setUser(null))
            .finally(() => setLoading(false));
    }, []);

    if (loading) {
        return (
            <div className="loading-screen">
                <div className="loading-spinner"></div>
                <div>Loading Disaster Recovery Management Tool...</div>
            </div>
        );
    }

    return user ? (
        <Dashboard
            user={user}
            onLogout={() => {
                clearActionLogsStorage();
                setUser(null);
            }}
        />
    ) : (
        <Login onLogin={setUser} />
    );
}

/* ═══════════════════════════════════════════
   LOGIN PAGE
   ═══════════════════════════════════════════ */
function Login({ onLogin }) {
    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [showPassword, setShowPassword] = useState(false);
    const [error, setError] = useState('');
    const [submitting, setSubmitting] = useState(false);

    const handleSubmit = async (e) => {
        e.preventDefault();
        setError('');
        setSubmitting(true);
        try {
            const res = await fetchWithTimeout('/api/login', {
                timeout: 30000,
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username, password })
            });
            if (res.ok) {
                const meRes = await fetchWithTimeout('/api/me', { timeout: 30000 });
                const userData = await meRes.json();
                onLogin(userData);
            } else {
                setError('Invalid username or password');
            }
        } catch (err) {
            setError('Unable to connect to server');
        } finally {
            setSubmitting(false);
        }
    };

    return (
        <div className="login-container">
            <div className="login-box" data-aos="fade-up">
                <div className="login-header">
                    <div className="brand-dot" style={{ backgroundColor: "var(--danger)", boxShadow: "0 0 8px var(--danger)" }}></div>
                    <h2>DRMT</h2>
                </div>
                <p className="login-subtitle">Sign in to access position monitor & emergency controls</p>
                {error && <div className="error-alert">{error}</div>}
                <form onSubmit={handleSubmit}>
                    <div className="form-group">
                        <label>Username</label>
                        <input
                            type="text"
                            placeholder="Enter username"
                            value={username}
                            onChange={e => setUsername(e.target.value)}
                            required
                        />
                    </div>
                    <div className="form-group">
                        <label>Password</label>
                        <div className="password-input-wrapper">
                            <input
                                type={showPassword ? "text" : "password"}
                                placeholder="Enter password"
                                value={password}
                                onChange={e => setPassword(e.target.value)}
                                required
                            />
                            <button
                                type="button"
                                className="password-toggle-btn"
                                onClick={() => setShowPassword(prev => !prev)}
                                title={showPassword ? "Hide password" : "Show password"}
                                aria-label={showPassword ? "Hide password" : "Show password"}
                                tabIndex={-1}
                            >
                                {showPassword ? (
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                                        <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path>
                                        <line x1="1" y1="2" x2="23" y2="23"></line>
                                    </svg>
                                ) : (
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                                        <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path>
                                        <circle cx="12" cy="12" r="3"></circle>
                                    </svg>
                                )}
                            </button>
                        </div>
                    </div>
                    <button type="submit" disabled={submitting} className="btn-primary">
                        {submitting ? 'Authenticating...' : 'Sign In'}
                    </button>
                </form>
            </div>
        </div>
    );
}

/* ═══════════════════════════════════════════
   SERVER HEALTH MONITOR  (nav pills)
   ═══════════════════════════════════════════ */
const ServerHealthMonitor = () => {
    const [servers, setServers] = React.useState({});

    React.useEffect(() => {
        const fetchHealth = () => {
            fetchWithTimeout('/api/health', {
                timeout: 30000,
                headers: { 'Authorization': `Bearer ${localStorage.getItem('drmt_token')}` }
            })
                .then(res => res.json())
                .then(data => { if (data) setServers(data); })
                .catch(err => console.error("Health check error:", err));
        };
        fetchHealth();
        const interval = setInterval(fetchHealth, 5000);
        return () => clearInterval(interval);
    }, []);

    const serverList = Object.entries(servers).slice(0, 3);
    if (serverList.length === 0) return null;

    return (
        <div className="health-monitor-group">
            {serverList.map(([name, data]) => {
                const isUp = data.status === 'UP';
                const pingTime = data.query_time ? data.query_time.split(' ')[1] : '--:--:--';
                const successTime = data.last_successful_time ? data.last_successful_time.split(' ')[1] : '--:--:--';
                const tooltip = `${name}: ${data.status || (isUp ? 'UP' : 'DOWN')} | Ping: ${pingTime} | OK: ${successTime}`;
                return (
                    <div key={name} className={`health-pill ${isUp ? 'status-up' : 'status-down'}`} title={tooltip}>
                        <span className="health-dot" />
                        <span className="health-name">{name}</span>
                        <span className="health-status-badge">{isUp ? 'OK' : 'ERR'}</span>
                    </div>
                );
            })}
        </div>
    );
};

/* ═══════════════════════════════════════════
   CLIENT NAME MAPPING HELPERS
   ═══════════════════════════════════════════ */
const CLIENT_NAME_MAP = {
    'P645M1': 'Manoj mStock Demo',
    'P645M2': 'Jagdeesh Sawant',
    'P645M6': 'Rinku Singh',
    'FZ48062': 'Rinku Singh',
    '2812175': 'Angand Singh',
    '1905469': 'Dilip Kushwah',
    '1923416': 'Rakesh Alice Demo',
    '807663': 'Manoj Singh'
};

const getDisplayUsername = (pos) => {
    if (!pos) return '';
    return pos.username || CLIENT_NAME_MAP[pos.client_id] || pos.client_id || pos.user_id || '';
};

/* ═══════════════════════════════════════════
   ACTION LOG WIDGET  (fixed, hover-expand)
   ═══════════════════════════════════════════ */
const ActionLogWidget = () => {
    const [activeTab, setActiveTab] = React.useState(() => {
        try {
            const saved = localStorage.getItem('drmt_active_log_tab');
            return (saved === 'auth' || saved === 'blocked') ? saved : 'auth';
        } catch {
            return 'auth';
        }
    });
    const [logs, setLogs] = React.useState(() => {
        try {
            const saved = localStorage.getItem('drmt_active_log_tab');
            const initialTab = (saved === 'auth' || saved === 'blocked') ? saved : 'auth';
            const cached = localStorage.getItem(`drmt_logs_${initialTab}`);
            return cached ? JSON.parse(cached) : [];
        } catch {
            return [];
        }
    });
    const [isOpen, setIsOpen] = React.useState(() => {
        try {
            return localStorage.getItem('drmt_action_log_open') === 'true';
        } catch {
            return false;
        }
    });
    const [actionFeedback, setActionFeedback] = React.useState(null);
    const [countdown, setCountdown] = React.useState(90);
    const [showCountdown, setShowCountdown] = React.useState(false);
    const [refreshAttempts, setRefreshAttempts] = React.useState(() => {
        try {
            const saved = sessionStorage.getItem('drmt_refresh_attempts');
            return saved ? JSON.parse(saved) : {};
        } catch {
            return {};
        }
    });
    const [tokenRefreshAttempts, setTokenRefreshAttempts] = React.useState(() => {
        try {
            const saved = sessionStorage.getItem('drmt_token_refresh_attempts');
            return saved ? JSON.parse(saved) : {};
        } catch {
            return {};
        }
    });
    const [retryingIds, setRetryingIds] = React.useState({});
    const [retryingTokenIds, setRetryingTokenIds] = React.useState({});

    React.useEffect(() => {
        try {
            sessionStorage.setItem('drmt_refresh_attempts', JSON.stringify(refreshAttempts));
        } catch { }
    }, [refreshAttempts]);

    React.useEffect(() => {
        try {
            sessionStorage.setItem('drmt_token_refresh_attempts', JSON.stringify(tokenRefreshAttempts));
        } catch { }
    }, [tokenRefreshAttempts]);

    React.useEffect(() => {
        const handler = () => {
            setShowCountdown(true);
            setCountdown(90);
        };
        window.addEventListener('drmt_refresh_credentials_clicked', handler);
        return () => window.removeEventListener('drmt_refresh_credentials_clicked', handler);
    }, []);

    React.useEffect(() => {
        if (logs.length === 0 && showCountdown) {
            setShowCountdown(false);
        }
    }, [logs.length, showCountdown]);

    React.useEffect(() => {
        if (logs.length > 0) {
            const activeIds = new Set(logs.map(u => u.client_id));
            setRefreshAttempts(prev => {
                let changed = false;
                const next = { ...prev };
                for (const cid in next) {
                    if (!activeIds.has(cid)) {
                        delete next[cid];
                        changed = true;
                    }
                }
                return changed ? next : prev;
            });
            setTokenRefreshAttempts(prev => {
                let changed = false;
                const next = { ...prev };
                for (const cid in next) {
                    if (!activeIds.has(cid)) {
                        delete next[cid];
                        changed = true;
                    }
                }
                return changed ? next : prev;
            });
        }
    }, [logs]);

    const mergeAndSaveLogs = React.useCallback((incomingList, tab) => {
        if (!Array.isArray(incomingList)) return;

        if (tab === 'blocked') {
            setLogs(incomingList);
            try {
                localStorage.setItem(`drmt_logs_${tab}`, JSON.stringify(incomingList));
            } catch { }
            return;
        }

        setLogs(prevLogs => {
            const seen = new Set();
            const merged = [];

            for (const item of [...incomingList, ...prevLogs]) {
                if (!item) continue;
                if (item.message && item.message.includes('🔄 Authenticating')) {
                    continue;
                }
                if (item.message && item.message.includes('[token:')) {
                    item.message = item.message.replace(/\s*\[token:\s*[^\]]*\]/g, '');
                }
                const key = item.id != null ? String(item.id) : `${item.timestamp || ''}_${item.message || ''}`;
                if (!seen.has(key)) {
                    seen.add(key);
                    merged.push(item);
                }
            }

            const capped = merged.slice(0, 150);
            try {
                localStorage.setItem(`drmt_logs_${tab}`, JSON.stringify(capped));
            } catch { }
            return capped;
        });
    }, []);

    const fetchLogs = React.useCallback(() => {
        let url;
        if (activeTab === 'blocked') {
            url = '/api/blocked-users';
        } else {
            url = `/api/logs?type=${activeTab}`;
        }
        fetchWithTimeout(url, {
            timeout: 10000,
            headers: { 'Authorization': `Bearer ${localStorage.getItem('drmt_token')}` }
        })
            .then(res => res.json())
            .then(data => {
                let incoming = [];
                if (Array.isArray(data)) {
                    incoming = data;
                } else if (data && Array.isArray(data.data)) {
                    incoming = data.data;
                } else if (data && Array.isArray(data.users)) {
                    incoming = data.users;
                }
                mergeAndSaveLogs(incoming, activeTab);
            })
            .catch(() => { });
    }, [activeTab, mergeAndSaveLogs]);

    React.useEffect(() => {
        fetchLogs();
        const interval = setInterval(fetchLogs, 3000);
        return () => clearInterval(interval);
    }, [fetchLogs]);

    React.useEffect(() => {
        if (!showCountdown || (activeTab === 'blocked' && logs.length === 0)) {
            setCountdown(90);
            return;
        }
        const timer = setInterval(() => {
            setCountdown(prev => {
                if (prev <= 1) {
                    fetchLogs();
                    return 90;
                }
                return prev - 1;
            });
        }, 1000);
        return () => clearInterval(timer);
    }, [fetchLogs, activeTab, logs.length, showCountdown]);

    const handleRefreshAccount = async (user) => {
        const cid = user.client_id;
        if (!cid || retryingIds[cid] || (refreshAttempts[cid] || 0) >= 1) return;

        setShowCountdown(true);
        setCountdown(90);

        // Immediately mark as attempted so button hides instantly on click
        setRefreshAttempts(prev => ({ ...prev, [cid]: 1 }));
        setRetryingIds(prev => ({ ...prev, [cid]: true }));
        setActionFeedback(null);

        const startTime = Date.now();
        try {
            const res = await fetchWithTimeout('/api/blocked-users/retry', {
                method: 'POST',
                timeout: 30000,
                headers: {
                    'Content-Type': 'application/json',
                    'Authorization': `Bearer ${localStorage.getItem('drmt_token')}`
                },
                body: JSON.stringify({ client_id: cid })
            });
            const data = await res.json();

            // Ensure smooth visual transition with minimum duration (~500ms)
            const elapsed = Date.now() - startTime;
            if (elapsed < 500) {
                await new Promise(r => setTimeout(r, 500 - elapsed));
            }

            if (data && data.success) {
                setRefreshAttempts(prev => {
                    const next = { ...prev };
                    delete next[cid];
                    return next;
                });
                fetchLogs();
            } else {
                fetchLogs();
            }
        } catch (err) {
            // Background retry loop continues
        } finally {
            setRetryingIds(prev => ({ ...prev, [cid]: false }));
        }
    };

    const handleRefreshToken = async (user) => {
        const cid = user.client_id;
        if (!cid || retryingTokenIds[cid] || (tokenRefreshAttempts[cid] || 0) >= 1) return;

        setShowCountdown(true);
        setCountdown(90);

        setTokenRefreshAttempts(prev => ({ ...prev, [cid]: 1 }));
        setRetryingTokenIds(prev => ({ ...prev, [cid]: true }));
        setActionFeedback(null);

        const startTime = Date.now();
        try {
            const res = await fetchWithTimeout('/api/blocked-users/refresh-token', {
                method: 'POST',
                timeout: 30000,
                headers: {
                    'Content-Type': 'application/json',
                    'Authorization': `Bearer ${localStorage.getItem('drmt_token')}`
                },
                body: JSON.stringify({ client_id: cid })
            });
            const data = await res.json();

            const elapsed = Date.now() - startTime;
            if (elapsed < 500) {
                await new Promise(r => setTimeout(r, 500 - elapsed));
            }

            if (data && data.success) {
                setTokenRefreshAttempts(prev => {
                    const next = { ...prev };
                    delete next[cid];
                    return next;
                });
                setRefreshAttempts(prev => {
                    const next = { ...prev };
                    delete next[cid];
                    return next;
                });
                fetchLogs();
            } else {
                fetchLogs();
            }
        } catch (err) {
            // Background retry loop continues
        } finally {
            setRetryingTokenIds(prev => ({ ...prev, [cid]: false }));
        }
    };

    const handleTabChange = (tab) => {
        setActiveTab(tab);
        setActionFeedback(null);
        try {
            localStorage.setItem('drmt_active_log_tab', tab);
            const cached = localStorage.getItem(`drmt_logs_${tab}`);
            setLogs(cached ? JSON.parse(cached) : []);
        } catch {
            setLogs([]);
        }
    };

    const toggleOpen = () => {
        setIsOpen(prev => {
            const next = !prev;
            try {
                localStorage.setItem('drmt_action_log_open', String(next));
            } catch { }
            return next;
        });
    };

    const handleRetryBlocked = async (clientId) => {
        if (!clientId || retryingId) return;
        setRetryingId(clientId);
        setActionFeedback(null);
        try {
            const res = await fetchWithTimeout('/api/blocked-users/retry', {
                method: 'POST',
                timeout: 15000,
                headers: {
                    'Content-Type': 'application/json',
                    'Authorization': `Bearer ${localStorage.getItem('drmt_token')}`
                },
                body: JSON.stringify({ client_id: clientId })
            });
            const data = await res.json();
            if (data && data.success) {
                setActionFeedback({ type: 'success', text: data.message || 'Re-authenticated successfully!' });
                fetchLogs();
            } else {
                setActionFeedback({ type: 'error', text: data?.message || 'Login failed with updated credentials' });
                fetchLogs();
            }
        } catch (err) {
            setActionFeedback({ type: 'error', text: 'Network request timed out or failed' });
        } finally {
            setRetryingId(null);
        }
    };

    const getLogIcon = (level, msg) => {
        const m = (msg || '').toLowerCase();
        if (level === 'ERROR' || m.includes('fail') || m.includes('error')) return '🔴';
        if (m.includes('success') || m.includes('placed') || m.includes('verified')) return '🟢';
        if (m.includes('in progress') || m.includes('dispatch') || m.includes('starting') || m.includes('booting')) return '🔄';
        if (level === 'WARN') return '⚠️';
        return 'ℹ️';
    };

    return (
        <div className="action-log-widget">
            <button
                className={`action-log-toggle ${isOpen ? 'active' : ''}`}
                onClick={toggleOpen}
                title="Notifications"
                aria-label="Notifications"
            >
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" />
                    <path d="M13.73 21a2 2 0 0 1-3.46 0" />
                </svg>
            </button>

            {isOpen && (
                <div className="action-log-dropdown">
                    <div className="action-log-header">
                        <div className="action-log-title">
                            Action Log
                        </div>
                        <div className="live-indicator">
                            <span className="live-dot" /> LIVE
                        </div>
                    </div>
                    <div className="action-log-tabs">
                        <button className={`action-log-tab ${activeTab === 'auth' ? 'active' : ''}`} onClick={() => handleTabChange('auth')}>Logs</button>
                        <button className={`action-log-tab ${activeTab === 'blocked' ? 'active' : ''}`} onClick={() => handleTabChange('blocked')}>Failed Auth</button>
                    </div>
                    <div className="action-log-content">
                        {activeTab === 'blocked' ? (
                            <div className="blocked-users-list">
                                <div className="blocked-list-toolbar">
                                    <div className="blocked-list-title">
                                        <span>Failed Account</span>
                                        <span className="blocked-count-pill">{logs.length}</span>
                                    </div>
                                    {showCountdown && logs.length > 0 && (
                                        <div className="auto-check-timer" title="Automatic retry loop checks credentials every 90 seconds">
                                            ⏱️ Auto-check in: <strong>{countdown}s</strong>
                                        </div>
                                    )}
                                </div>
                                {logs.length === 0 ? (
                                    <div style={{ padding: '24px 16px', textAlign: 'center', color: 'var(--text-dim)', fontSize: '11px' }}>
                                        No failed users
                                    </div>
                                ) : (
                                    logs.map((user, i) => {
                                        const cid = user.client_id;
                                        const attempts = refreshAttempts[cid] || 0;
                                        const tokenAttempts = tokenRefreshAttempts[cid] || 0;
                                        const isRetrying = !!retryingIds[cid];
                                        const isRetryingToken = !!retryingTokenIds[cid];
                                        const hasAttempted = attempts >= 1 || isRetrying;
                                        const hasTokenAttempted = tokenAttempts >= 1 || isRetryingToken;
                                        const displayName = (user.username && user.username !== cid)
                                            ? user.username
                                            : (getDisplayUsername(user) || cid);

                                        return (
                                            <div
                                                key={cid || i}
                                                className="blocked-user-card"
                                            >
                                                <div className="blocked-user-card-header">
                                                    <div className="blocked-user-identity">
                                                        <span className="blocked-user-broker">{user.broker || 'BROKER'}</span>
                                                        <span className="blocked-user-id" title={`Client ID: ${cid}`}>{displayName}</span>
                                                    </div>
                                                    <div className="blocked-user-actions">
                                                        {!hasAttempted ? (
                                                            <button
                                                                className="btn-refresh-account"
                                                                disabled={isRetrying || isRetryingToken}
                                                                onClick={(e) => {
                                                                    e.currentTarget.disabled = true;
                                                                    handleRefreshAccount(user);
                                                                }}
                                                                title={`Refresh credentials for ${displayName} (${cid})`}
                                                            >
                                                                <span className={`sync-icon ${isRetrying ? 'spinning' : ''}`}>⟳</span>
                                                                Refresh Credentials
                                                            </button>
                                                        ) : (
                                                            <div
                                                                className="btn-refresh-account countdown-mode"
                                                                title="Auto-checking credentials every 90 seconds"
                                                            >
                                                                <span className="countdown-clock-icon">⏱️</span>
                                                                <span className="countdown-clock-text">{countdown}s</span>
                                                            </div>
                                                        )}

                                                        {!hasTokenAttempted ? (
                                                            <button
                                                                className="btn-refresh-token"
                                                                disabled={isRetryingToken || isRetrying}
                                                                onClick={(e) => {
                                                                    e.currentTarget.disabled = true;
                                                                    handleRefreshToken(user);
                                                                }}
                                                                title={`Refresh access token using local database credentials for ${displayName} (${cid})`}
                                                            >
                                                                <span className={`sync-icon ${isRetryingToken ? 'spinning' : ''}`}>{isRetryingToken ? '⟳' : '🔑'}</span>
                                                                Refresh Token
                                                            </button>
                                                        ) : (
                                                            <div
                                                                className="btn-refresh-token countdown-mode"
                                                                title="Auto-checking credentials every 90 seconds"
                                                            >
                                                                <span className="countdown-clock-icon">⏱️</span>
                                                                <span className="countdown-clock-text">{countdown}s</span>
                                                            </div>
                                                        )}
                                                    </div>
                                                </div>

                                                <div className="blocked-user-status-msg">
                                                    Failed login: Please check your credentials.
                                                </div>
                                            </div>
                                        );
                                    })
                                )}
                            </div>
                        ) : (
                            logs.length === 0 ? (
                                <div style={{ padding: '16px', textAlign: 'center', color: 'var(--text-dim)', fontSize: '11px' }}>
                                    No recent activity
                                </div>
                            ) : (
                                logs
                                    .filter(log => {
                                        if (!log || !log.message) return true;
                                        const m = log.message;
                                        if (m.includes('🔄 Authenticating')) return false;
                                        if (m.includes('POSITION') || m.includes('LTP:') || m.includes('Standby') || m.includes('Holding')) return false;
                                        return true;
                                    })
                                    .map((log, i) => {
                                        const cleanMsg = (log.message || '').replace(/\s*\[token:\s*[^\]]*\]/g, '');
                                        return (
                                            <div key={i} className="log-entry">
                                                <div className="log-icon">{getLogIcon(log.level, cleanMsg)}</div>
                                                <div className="log-details">
                                                    <div className="log-message">{cleanMsg}</div>
                                                    <div className="log-meta">{log.timestamp}</div>
                                                </div>
                                            </div>
                                        );
                                    })
                            )
                        )}
                    </div>
                </div>
            )}
        </div>
    );
};


/* ═══════════════════════════════════════════
   MAIN DASHBOARD
   ═══════════════════════════════════════════ */

const getPositionProduct = (pos) => {
    if (!pos) return '';
    return (
        pos.product_type
        || pos.productType
        || pos.product
        || pos.Product
        || pos.prd
        || pos.pc
        || pos.Pcode
        || ''
    );
};

const isHoldingProduct = (productType) => {
    if (!productType) return false;
    const pt = String(productType).toUpperCase().trim();
    return pt === 'CNC' || pt === 'DELIVERY' || pt === 'LONGTERM' || pt === 'MTF' || pt === 'C';
};

const isIntradayProduct = (productType) => {
    const pt = String(productType || '').toUpperCase().trim();
    if (!pt) return true;
    if (isHoldingProduct(pt)) return false;
    return pt === 'INTRADAY' || pt === 'MIS' || pt === 'BO' || pt === 'CO' || pt === 'I' || pt === 'NRML' || pt === 'NORMAL' || pt === 'CARRYFORWARD' || pt === 'MARGIN' || pt === 'M' || pt.includes('INTRADAY');
};

const getDisplayProduct = (productType) => {
    const pt = String(productType || '').toUpperCase().trim();
    if (!pt) return 'INTRADAY';
    return isIntradayProduct(pt) ? 'INTRADAY' : pt;
};

function CustomFilterDropdown({ label, options, value, onChange, disabled }) {
    const [isOpen, setIsOpen] = useState(false);
    const dropdownRef = useRef(null);

    useEffect(() => {
        const handleClickOutside = (e) => {
            if (dropdownRef.current && !dropdownRef.current.contains(e.target)) {
                setIsOpen(false);
            }
        };
        document.addEventListener('mousedown', handleClickOutside);
        return () => document.removeEventListener('mousedown', handleClickOutside);
    }, []);

    const selectedOpt = options.find(o => o.value === value);
    const isDefault = options.length > 0 && options[0].value === value;
    const displayText = isDefault ? label : (selectedOpt ? selectedOpt.label : label);

    return (
        <div ref={dropdownRef} className="custom-filter-dropdown">
            <button
                type="button"
                className={`filter-select custom-dropdown-btn ${isOpen ? 'is-open' : ''} ${!isDefault ? 'has-active-filter' : ''}`}
                onClick={() => !disabled && setIsOpen(prev => !prev)}
                disabled={disabled}
                title={`${label}: ${selectedOpt ? selectedOpt.label : label}`}
                aria-label={label}
                aria-haspopup="listbox"
                aria-expanded={isOpen}
            >
                <span>{displayText}</span>
            </button>

            {isOpen && (
                <div className="custom-dropdown-menu" role="listbox">
                    {options.map((opt) => {
                        const isSelected = opt.value === value;
                        return (
                            <button
                                key={opt.value}
                                type="button"
                                role="option"
                                aria-selected={isSelected}
                                className={`custom-dropdown-item ${isSelected ? 'active' : ''}`}
                                onClick={() => {
                                    onChange(opt.value);
                                    setIsOpen(false);
                                }}
                            >
                                <span>{opt.label}</span>
                            </button>
                        );
                    })}
                </div>
            )}
        </div>
    );
}

/* ═══════════════════════════════════════════
   DRAGGABLE CONFIRMATION MODAL (ORIGINAL UI)
   ═══════════════════════════════════════════ */
const buildMppPositionKey = (p) => {
    if (!p) return '';
    return [p.broker, p.client_id, p.symbol, p.exchange, p.product_type]
        .map(v => String(v || '').trim().toUpperCase())
        .join(':');
};

const roundTickPrice = (val) => {
    const n = Number(val);
    if (!Number.isFinite(n) || n <= 0) return '';
    return (Math.max(0.05, Math.round(n / 0.05) * 0.05)).toFixed(2);
};

function DraggableEditMppModal({ order, livePosition, onClose, onSave, onCancelOrder, busy }) {
    if (!order) return null;

    const currentPos = livePosition || order;
    const liveLtp = Number(currentPos.ltp || 0);
    const chaseSec = order.chase_interval_sec || (String(order.instrument_type || '').toUpperCase() === 'OPTIDX' ? 5 : 30);

    const [limitInput, setLimitInput] = useState(() => roundTickPrice(order.limit_price || liveLtp) || '');
    const [autoChase, setAutoChase] = useState(() => order.auto_chase !== false);
    const [localError, setLocalError] = useState('');

    useEffect(() => {
        setLimitInput(roundTickPrice(order.limit_price || liveLtp) || '');
        setAutoChase(order.auto_chase !== false);
        setLocalError('');
    }, [order.broker_order_id, order.position_key]);

    const [pos, setPos] = useState(() => {
        const defaultW = 440;
        const defaultH = 340;
        const x = Math.max(16, Math.round((window.innerWidth - defaultW) / 2));
        const y = Math.max(48, Math.round((window.innerHeight - defaultH) / 3));
        return { x, y };
    });
    const [isDragging, setIsDragging] = useState(false);
    const dragRef = useRef({ startX: 0, startY: 0, initX: 0, initY: 0 });
    const modalRef = useRef(null);

    const handleMouseDown = (e) => {
        if (e.button !== 0 || e.target.closest('button')) return;
        setIsDragging(true);
        dragRef.current = { startX: e.clientX, startY: e.clientY, initX: pos.x, initY: pos.y };
        e.preventDefault();
    };

    const handleTouchStart = (e) => {
        if (e.target.closest('button') || !e.touches[0]) return;
        const t = e.touches[0];
        setIsDragging(true);
        dragRef.current = { startX: t.clientX, startY: t.clientY, initX: pos.x, initY: pos.y };
    };

    useEffect(() => {
        if (!isDragging) return;
        const moveTo = (cx, cy) => {
            const dx = cx - dragRef.current.startX;
            const dy = cy - dragRef.current.startY;
            const el = modalRef.current;
            const w = el ? el.offsetWidth : 440;
            const h = el ? el.offsetHeight : 340;
            setPos({
                x: Math.min(Math.max(10, dragRef.current.initX + dx), Math.max(10, window.innerWidth - w - 10)),
                y: Math.min(Math.max(10, dragRef.current.initY + dy), Math.max(10, window.innerHeight - h - 10))
            });
        };
        const handleMouseMove = (e) => moveTo(e.clientX, e.clientY);
        const handleTouchMove = (e) => { if (e.touches[0]) moveTo(e.touches[0].clientX, e.touches[0].clientY); };
        const handleEnd = () => setIsDragging(false);
        window.addEventListener('mousemove', handleMouseMove);
        window.addEventListener('mouseup', handleEnd);
        window.addEventListener('touchmove', handleTouchMove, { passive: true });
        window.addEventListener('touchend', handleEnd);
        return () => {
            window.removeEventListener('mousemove', handleMouseMove);
            window.removeEventListener('mouseup', handleEnd);
            window.removeEventListener('touchmove', handleTouchMove);
            window.removeEventListener('touchend', handleEnd);
        };
    }, [isDragging]);

    const handleSubmit = (e) => {
        e.preventDefault();
        const parsed = Number(limitInput);
        if (!Number.isFinite(parsed) || parsed <= 0) {
            setLocalError('Please enter a valid positive limit price.');
            return;
        }
        setLocalError('');
        onSave(order, parsed, autoChase);
    };

    return (
        <div className="modal-overlay">
            <div
                ref={modalRef}
                className={`modal-content draggable-modal-content ${isDragging ? 'is-dragging' : ''}`}
                style={{ left: `${pos.x}px`, top: `${pos.y}px` }}
            >
                <div className="modal-header-draggable" onMouseDown={handleMouseDown} onTouchStart={handleTouchStart}>
                    <h3>Edit Limit Price</h3>
                    <button type="button" className="modal-close-icon-btn" onClick={onClose} title="Close">✕</button>
                </div>

                <div className="mpp-modal-summary">
                    <div className="mpp-summary-top">
                        <span className="font-semibold">{order.symbol}</span>
                        <span className="polling-badge">{order.instrument_type || 'OPT'}</span>
                    </div>
                    <div className="mpp-summary-grid">
                        <span>Broker: <strong>{order.broker}</strong> ({order.client_id})</span>
                        <span>Qty: <strong className="tabular">{order.quantity}</strong></span>
                        <span>Order: <strong className="tabular">{order.broker_order_id}</strong></span>
                        <span>Live LTP: <strong className="tabular">₹{liveLtp.toFixed(2)}</strong></span>
                    </div>
                </div>

                <form onSubmit={handleSubmit}>
                    <div className="form-group mpp-form-group">
                        <label htmlFor="mpp-limit-input">Limit Price (₹)</label>
                        <div className="mpp-input-group">
                            <input
                                id="mpp-limit-input"
                                type="number"
                                step="0.05"
                                min="0.05"
                                className="tabular"
                                value={limitInput}
                                onChange={e => setLimitInput(e.target.value)}
                                disabled={busy}
                                autoFocus
                            />
                            <button
                                type="button"
                                className="mpp-btn-secondary mpp-snap-btn"
                                disabled={busy || liveLtp <= 0}
                                onClick={() => setLimitInput(roundTickPrice(liveLtp))}
                                title="Set limit price to current live LTP"
                            >
                                Snap LTP
                            </button>
                        </div>
                    </div>

                    <label className="mpp-chase-row">
                        <input
                            type="checkbox"
                            checked={autoChase}
                            onChange={e => setAutoChase(e.target.checked)}
                            disabled={busy}
                        />
                        <span>Auto-chase live LTP ({chaseSec}s interval)</span>
                    </label>

                    {localError && <div className="error-alert mpp-error-inline">{localError}</div>}

                    <div className="modal-actions mpp-modal-footer">
                        <button
                            type="button"
                            onClick={() => onCancelOrder(order)}
                            className="btn-action-close mpp-footer-cancel-order"
                            disabled={busy}
                        >
                            Cancel Order
                        </button>
                        <div className="mpp-footer-right">
                            <button type="button" onClick={onClose} className="btn-cancel" disabled={busy}>Close</button>
                            <button type="submit" className="btn-primary mpp-footer-save" disabled={busy}>
                                {busy ? 'Saving...' : 'Update Limit'}
                            </button>
                        </div>
                    </div>
                </form>
            </div>
        </div>
    );
}

function DraggableConfirmationModal({ modalConfig }) {
    if (!modalConfig) return null;

    // Draggable position state clamped to viewport
    const [pos, setPos] = useState(() => {
        const defaultW = 440;
        const defaultH = 240;
        const x = Math.max(16, Math.round((window.innerWidth - defaultW) / 2));
        const y = Math.max(48, Math.round((window.innerHeight - defaultH) / 3));
        return { x, y };
    });

    const [isDragging, setIsDragging] = useState(false);
    const dragRef = useRef({ startX: 0, startY: 0, initX: 0, initY: 0 });
    const modalRef = useRef(null);

    // Keep dialog within viewport on window resize
    useEffect(() => {
        const handleResize = () => {
            const el = modalRef.current;
            const w = el ? el.offsetWidth : 440;
            const h = el ? el.offsetHeight : 240;
            setPos(prev => ({
                x: Math.max(10, Math.min(window.innerWidth - w - 10, prev.x)),
                y: Math.max(10, Math.min(window.innerHeight - h - 10, prev.y))
            }));
        };
        window.addEventListener('resize', handleResize);
        return () => window.removeEventListener('resize', handleResize);
    }, []);

    // Mouse drag start
    const handleMouseDown = (e) => {
        if (e.button !== 0) return;
        if (e.target.closest('button')) return;
        setIsDragging(true);
        dragRef.current = {
            startX: e.clientX,
            startY: e.clientY,
            initX: pos.x,
            initY: pos.y
        };
        e.preventDefault();
    };

    // Touch drag start
    const handleTouchStart = (e) => {
        if (e.target.closest('button')) return;
        const t = e.touches[0];
        setIsDragging(true);
        dragRef.current = {
            startX: t.clientX,
            startY: t.clientY,
            initX: pos.x,
            initY: pos.y
        };
    };

    // Drag move & end handlers
    useEffect(() => {
        if (!isDragging) return;

        const handleMouseMove = (e) => {
            const dx = e.clientX - dragRef.current.startX;
            const dy = e.clientY - dragRef.current.startY;
            const el = modalRef.current;
            const w = el ? el.offsetWidth : 440;
            const h = el ? el.offsetHeight : 240;
            const maxX = Math.max(10, window.innerWidth - w - 10);
            const maxY = Math.max(10, window.innerHeight - h - 10);
            setPos({
                x: Math.min(Math.max(10, dragRef.current.initX + dx), maxX),
                y: Math.min(Math.max(10, dragRef.current.initY + dy), maxY)
            });
        };

        const handleTouchMove = (e) => {
            if (!e.touches[0]) return;
            const t = e.touches[0];
            const dx = t.clientX - dragRef.current.startX;
            const dy = t.clientY - dragRef.current.startY;
            const el = modalRef.current;
            const w = el ? el.offsetWidth : 440;
            const h = el ? el.offsetHeight : 240;
            const maxX = Math.max(10, window.innerWidth - w - 10);
            const maxY = Math.max(10, window.innerHeight - h - 10);
            setPos({
                x: Math.min(Math.max(10, dragRef.current.initX + dx), maxX),
                y: Math.min(Math.max(10, dragRef.current.initY + dy), maxY)
            });
        };

        const handleDragEnd = () => setIsDragging(false);

        window.addEventListener('mousemove', handleMouseMove);
        window.addEventListener('mouseup', handleDragEnd);
        window.addEventListener('touchmove', handleTouchMove, { passive: false });
        window.addEventListener('touchend', handleDragEnd);

        return () => {
            window.removeEventListener('mousemove', handleMouseMove);
            window.removeEventListener('mouseup', handleDragEnd);
            window.removeEventListener('touchmove', handleTouchMove);
            window.removeEventListener('touchend', handleDragEnd);
        };
    }, [isDragging]);

    return (
        <div className="modal-overlay modal-draggable-overlay">
            <div
                ref={modalRef}
                className={`modal-content draggable-modal-content ${isDragging ? 'is-dragging' : ''}`}
                style={{ left: `${pos.x}px`, top: `${pos.y}px` }}
            >
                <div
                    className="modal-header-draggable"
                    onMouseDown={handleMouseDown}
                    onTouchStart={handleTouchStart}
                    title="Click and drag to move dialog"
                >
                    <h3>{modalConfig.title}</h3>
                    <button
                        type="button"
                        className="modal-close-icon-btn"
                        onClick={modalConfig.onCancel}
                        title="Close"
                        aria-label="Close"
                    >
                        ✕
                    </button>
                </div>
                <p className="modal-message">{modalConfig.message}</p>
                <div className="modal-actions">
                    <button onClick={modalConfig.onCancel} className="btn-cancel">Cancel</button>
                    <button onClick={modalConfig.onConfirm} className="btn-confirm-exit">Confirm Exit</button>
                </div>
            </div>
        </div>
    );
}

function Dashboard({ user, onLogout }) {
    // CODE FLIP FOR TESTING: Change to 'true' to force 5s polling regardless of market hours or tab visibility
    const TEST_MODE_FORCE_POLL = true;

    const [isVisible, setIsVisible] = useState(!document.hidden);
    const [pollingStatus, setPollingStatus] = useState('Active');

    useEffect(() => {
        const handleVisibility = () => setIsVisible(!document.hidden);
        document.addEventListener('visibilitychange', handleVisibility);
        return () => document.removeEventListener('visibilitychange', handleVisibility);
    }, []);

    /* ── Core State ── */
    const [toasts, setToasts] = useState([]);
    const [positions, setPositions] = useState([]);
    const [lastSync, setLastSync] = useState(null);
    const [activeTab, setActiveTab] = useState('running');

    const [isFetchingPositions, setIsFetchingPositions] = useState(false);
    const [isExporting, setIsExporting] = useState(false);
    const [isLoggingOut, setIsLoggingOut] = useState(false);
    const [isRefreshingCreds, setIsRefreshingCreds] = useState(false);

    /* ── Theme ── */
    const [theme, setTheme] = useState(() => localStorage.getItem('theme') || 'dark');
    useEffect(() => {
        document.documentElement.setAttribute('data-theme', theme);
        localStorage.setItem('theme', theme);
    }, [theme]);

    /* ── Filters (Running) ── */
    const [searchQuery, setSearchQuery] = useState('');
    const debouncedSearchQuery = useDebounce(searchQuery, 500);
    const [selectedBroker, setSelectedBroker] = useState('ALL');
    const [selectedUser, setSelectedUser] = useState('ALL');
    const [selectedTradeType, setSelectedTradeType] = useState('ALL');
    const [selectedProduct, setSelectedProduct] = useState('INTRADAY');
    const [selectedPnlStatus, setSelectedPnlStatus] = useState('BOTH');

    /* ── Selection & Pagination ── */
    const [selectedIds, setSelectedIds] = useState(new Set());
    const [currentPage, setCurrentPage] = useState(1);
    const pageSize = 50;

    /* ── Modal & Exit ── */
    const [modalConfig, setModalConfig] = useState(null);
    const [editMppOrder, setEditMppOrder] = useState(null);
    const [pendingMppList, setPendingMppList] = useState([]);
    const [mppBusyKey, setMppBusyKey] = useState(null);
    const [pendingOnly, setPendingOnly] = useState(false);
    const [isExiting, setIsExiting] = useState(false);
    const isActionLocked = isExiting || isExporting || isLoggingOut;

    const fetchPendingMpp = async () => {
        try {
            const res = await fetch('/api/mpp/pending');
            if (res.ok) {
                const data = await res.json();
                if (data && Array.isArray(data.orders)) {
                    setPendingMppList(data.orders);
                }
            }
        } catch (e) {
            console.debug("Failed to fetch pending MPP orders:", e);
        }
    };

    useEffect(() => {
        fetchPendingMpp();
    }, []);

    const mergedPendingMpp = useMemo(() => {
        const byKey = new Map();
        (positions || []).forEach(p => {
            if (p && p.mpp_status === 'PENDING') {
                const k = buildMppPositionKey(p);
                byKey.set(k, { ...p, position_key: k });
            }
        });
        (pendingMppList || []).forEach(o => {
            if (!o) return;
            const k = o.position_key || buildMppPositionKey(o);
            const existing = byKey.get(k);
            if (!existing) {
                byKey.set(k, { ...o, position_key: k });
            } else {
                byKey.set(k, {
                    ...o,
                    ...existing,
                    instrument_type: o.instrument_type || existing.instrument_type,
                    chase_interval_sec: o.chase_interval_sec || existing.chase_interval_sec,
                    position_key: k,
                });
            }
        });
        return Array.from(byKey.values());
    }, [positions, pendingMppList]);

    useEffect(() => {
        if (mergedPendingMpp.length === 0 && pendingOnly) {
            setPendingOnly(false);
        }
    }, [mergedPendingMpp.length, pendingOnly]);

    const handleSaveMppLimit = async (order, newPrice, autoChase) => {
        const posKey = order.position_key || buildMppPositionKey(order);
        const busyId = order.broker_order_id || posKey;
        setMppBusyKey(busyId);
        try {
            const res = await fetch('/api/mpp/update-limit', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    position_key: posKey,
                    broker_order_id: order.broker_order_id,
                    broker: order.broker,
                    client_id: order.client_id,
                    limit_price: newPrice,
                    auto_chase: autoChase,
                }),
            });
            const data = await res.json();
            if (res.ok && data.success) {
                addToast(`✏️ Updated ${order.symbol} limit to ₹${Number(data.limit_price || newPrice).toFixed(2)}`, 'success');
                setPositions(prev => prev.map(p =>
                    buildMppPositionKey(p) === posKey
                        ? { ...p, limit_price: data.limit_price ?? newPrice, auto_chase: data.auto_chase ?? autoChase }
                        : p
                ));
                setPendingMppList(prev => prev.map(o =>
                    (o.position_key || buildMppPositionKey(o)) === posKey
                        ? { ...o, limit_price: data.limit_price ?? newPrice, auto_chase: data.auto_chase ?? autoChase }
                        : o
                ));
                setEditMppOrder(null);
            } else if (data.status === 'EXECUTED') {
                addToast(`✅ ${data.message || `${order.symbol} already filled`}`, 'success');
                setPositions(prev => prev.filter(p => buildMppPositionKey(p) !== posKey));
                setPendingMppList(prev => prev.filter(o => (o.position_key || buildMppPositionKey(o)) !== posKey));
                setEditMppOrder(null);
                fetchExecutedPositions();
            } else if (data.status === 'CANCELLED') {
                addToast(`🚫 ${data.message || `${order.symbol} cancelled`}`, 'warning');
                setPositions(prev => prev.map(p =>
                    buildMppPositionKey(p) === posKey
                        ? { ...p, mpp_status: '', broker_order_id: '', limit_price: 0 }
                        : p
                ));
                setPendingMppList(prev => prev.filter(o => (o.position_key || buildMppPositionKey(o)) !== posKey));
                setEditMppOrder(null);
            } else {
                addToast(`❌ ${data.message || 'Failed to update MPP limit price'}`, 'error');
            }
        } catch (err) {
            addToast(`❌ Network error updating limit price`, 'error');
        } finally {
            setMppBusyKey(null);
        }
    };

    const handleCancelMppOrder = async (order) => {
        const posKey = order.position_key || buildMppPositionKey(order);
        const busyId = order.broker_order_id || posKey;
        setMppBusyKey(busyId);
        try {
            const res = await fetch('/api/mpp/cancel', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    position_key: posKey,
                    broker_order_id: order.broker_order_id,
                    broker: order.broker,
                    client_id: order.client_id,
                }),
            });
            const data = await res.json();
            if ((res.ok && data.success) || data.status === 'CANCELLED') {
                addToast(`🚫 Cancelled MPP order for ${order.symbol} — position unlocked`, 'info');
                setPositions(prev => prev.map(p =>
                    buildMppPositionKey(p) === posKey
                        ? { ...p, mpp_status: '', broker_order_id: '', limit_price: 0 }
                        : p
                ));
                setPendingMppList(prev => prev.filter(o => (o.position_key || buildMppPositionKey(o)) !== posKey));
                setEditMppOrder(prev => (prev && buildMppPositionKey(prev) === posKey ? null : prev));
            } else if (data.status === 'EXECUTED') {
                addToast(`✅ ${data.message || `${order.symbol} already executed`}`, 'success');
                setPositions(prev => prev.filter(p => buildMppPositionKey(p) !== posKey));
                setPendingMppList(prev => prev.filter(o => (o.position_key || buildMppPositionKey(o)) !== posKey));
                setEditMppOrder(null);
                fetchExecutedPositions();
            } else {
                addToast(`❌ ${data.message || 'Broker rejected order cancellation'}`, 'error');
            }
        } catch (err) {
            addToast(`❌ Network error cancelling MPP order`, 'error');
        } finally {
            setMppBusyKey(null);
        }
    };

    /* ── Toast helper ── */
    const addToast = (message, type = 'info') => {
        const id = Date.now() + Math.random();
        setToasts(prev => [...prev, { id, message, type }]);
        setTimeout(() => setToasts(prev => prev.filter(t => t.id !== id)), 5000);
    };

    /* ── Logout ── */
    const handleLogout = async () => {
        clearActionLogsStorage();
        try {
            await fetch('/api/logout', { method: 'POST' });
        } catch (e) {
            console.error("Logout error:", e);
        }
        onLogout();
    };

    /* ── WebSocket / Live Positions ── */
    const [wsConnected, setWsConnected] = useState(false);
    const reconnectAttempts = useRef(0);

    useEffect(() => {
        let isClosed = false;
        let isPostMarket = false;

        if (!TEST_MODE_FORCE_POLL) {
            try {
                const istTime = new Date(new Date().toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));
                const day = istTime.getDay();
                const mins = istTime.getHours() * 60 + istTime.getMinutes();
                isClosed = (day === 0 || day === 6 || mins < 530 || mins > 1435);
                isPostMarket = (mins >= 960 && mins <= 1435);
            } catch (e) {
                isClosed = false;
            }
        }

        if (isClosed && !TEST_MODE_FORCE_POLL) {
            setPollingStatus("Paused (Market Closed)");
            return;
        }

        const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const wsUrl = `${wsProtocol}//${window.location.host}/ws/positions`;

        let socket = null;
        let pingTimer = null;
        let reconnectTimer = null;

        const connect = () => {
            if (isClosed) return;
            setPollingStatus("Connecting...");
            socket = new WebSocket(wsUrl);
            socket.binaryType = "arraybuffer";

            socket.onopen = () => {
                if (isClosed) {
                    socket.close();
                    return;
                }
                setWsConnected(true);
                setPollingStatus("Connected (Live)");
                reconnectAttempts.current = 0;
                clearInterval(pingTimer);
                pingTimer = setInterval(() => {
                    if (socket && socket.readyState === WebSocket.OPEN) {
                        socket.send(new TextEncoder().encode(JSON.stringify({ type: "ping" })));
                    }
                }, 15000);
            };

            socket.onmessage = (event) => {
                if (isClosed) return;
                try {
                    let textData;
                    if (typeof event.data === 'string') {
                        textData = event.data;
                    } else {
                        textData = new TextDecoder("utf-8").decode(event.data);
                    }
                    const msg = JSON.parse(textData);
                    if (msg.type === "positions") {
                        const realPos = (msg.data || []).filter(p => p && p.broker && !p.broker.toUpperCase().includes('FAKE'));
                        setPositions(realPos);
                        setLastSync(new Date().toLocaleTimeString());
                        setPendingMppList(
                            realPos
                                .filter(p => p.mpp_status === 'PENDING')
                                .map(p => ({ ...p, position_key: buildMppPositionKey(p) }))
                        );
                    } else if (msg.type === "mpp_event") {
                        if (msg.status === "EXECUTED") {
                            addToast(`✅ MPP Filled: ${msg.broker} ${msg.symbol} @ ₹${Number(msg.traded_price || 0).toFixed(2)}`, "success");
                            setPositions(prev => prev.filter(p => buildMppPositionKey(p) !== msg.position_key && p.id !== msg.position_id));
                            setPendingMppList(prev => prev.filter(o => (o.position_key || buildMppPositionKey(o)) !== msg.position_key));
                            setEditMppOrder(prev => (prev && buildMppPositionKey(prev) === msg.position_key ? null : prev));
                            fetchExecutedPositions();
                        } else if (msg.status === "CANCELLED") {
                            addToast(`🚫 MPP Cancelled: ${msg.broker} ${msg.symbol} (${msg.reason || 'Unlocked'})`, "warning");
                            setPositions(prev => prev.map(p =>
                                buildMppPositionKey(p) === msg.position_key
                                    ? { ...p, mpp_status: '', broker_order_id: '', limit_price: 0 }
                                    : p
                            ));
                            setPendingMppList(prev => prev.filter(o => (o.position_key || buildMppPositionKey(o)) !== msg.position_key));
                            setEditMppOrder(prev => (prev && buildMppPositionKey(prev) === msg.position_key ? null : prev));
                        } else if (msg.status === "UPDATED") {
                            setPositions(prev => prev.map(p =>
                                buildMppPositionKey(p) === msg.position_key
                                    ? { ...p, limit_price: msg.limit_price, auto_chase: msg.auto_chase }
                                    : p
                            ));
                        }
                    } else if (msg.type === "status") {
                        setWsConnected(msg.connected);
                    } else if (msg.type === "error") {
                        addToast(msg.message || "WebSocket Error", "error");
                    }
                } catch (e) {
                    console.error("WS parse error", e);
                }
            };

            socket.onclose = () => {
                if (isClosed) return;
                setWsConnected(false);
                setPollingStatus("Disconnected / Connection Lost");
                clearInterval(pingTimer);
                clearTimeout(reconnectTimer);
                const attempt = reconnectAttempts.current;
                const maxDelay = 30000;
                const delay = Math.min(1000 * Math.pow(2, attempt), maxDelay);
                reconnectTimer = setTimeout(() => {
                    if (!isClosed) {
                        reconnectAttempts.current += 1;
                        connect();
                    }
                }, delay);
            };

            socket.onerror = (err) => console.error("WS error", err);
        };

        connect();

        return () => {
            isClosed = true;
            clearTimeout(reconnectTimer);
            clearInterval(pingTimer);
            if (socket) {
                socket.onclose = null;
                socket.onerror = null;
                socket.close();
            }
        };
    }, [TEST_MODE_FORCE_POLL]);

    /* ── Dynamic dropdown options (Running) ── */
    const brokersList = useMemo(() => {
        const set = new Set();
        positions.forEach(p => { if (p.broker) set.add(p.broker); });
        return Array.from(set).sort();
    }, [positions]);

    const usersList = useMemo(() => {
        const set = new Set();
        positions.forEach(p => {
            const u = getDisplayUsername(p);
            if (u) set.add(u);
        });
        return Array.from(set).sort();
    }, [positions]);

    /* ── Filtered positions ── */
    const filteredPositions = useMemo(() => {
        return positions
            .filter(pos => {
                if (pendingOnly && pos.mpp_status !== 'PENDING') return false;
                if (selectedBroker !== 'ALL' && pos.broker !== selectedBroker) return false;
                const displayName = getDisplayUsername(pos);
                if (selectedUser !== 'ALL' && displayName !== selectedUser && pos.client_id !== selectedUser) return false;
                if (selectedTradeType !== 'ALL') {
                    const side = (pos.transaction_type || pos.transaction || (pos.quantity > 0 ? 'BUY' : 'SELL')).toUpperCase();
                    if (side !== selectedTradeType) return false;
                }
                if (selectedProduct === 'INTRADAY' || selectedProduct === 'Intraday') {
                    const pt = getPositionProduct(pos);
                    if (!isIntradayProduct(pt)) return false;
                } else if (selectedProduct === 'HOLDING' || selectedProduct === 'HOLDING_DAY' || selectedProduct === 'Holding') {
                    const pt = getPositionProduct(pos);
                    if (isIntradayProduct(pt)) return false;
                }
                const pnlVal = typeof pos.pnl === 'number' ? pos.pnl : parseFloat(pos.pnl || 0);
                if (selectedPnlStatus === 'GAINER' || selectedPnlStatus === 'Gainer') {
                    if (pnlVal <= 0) return false;
                } else if (selectedPnlStatus === 'LOSER' || selectedPnlStatus === 'Loser') {
                    if (pnlVal >= 0) return false;
                }
                if (debouncedSearchQuery.trim() !== '') {
                    const q = debouncedSearchQuery.toLowerCase().trim();
                    const matchSymbol = (pos.symbol || '').toLowerCase().includes(q);
                    const matchClient = (displayName + ' ' + (pos.client_id || '')).toLowerCase().includes(q);
                    const matchBroker = (pos.broker || '').toLowerCase().includes(q);
                    const matchExchange = (pos.exchange || '').toLowerCase().includes(q);
                    const matchToken = (pos.token || '').toLowerCase().includes(q);
                    if (!matchSymbol && !matchClient && !matchBroker && !matchExchange && !matchToken) return false;
                }
                return true;
            })
            .sort((a, b) => (b.mpp_status === 'PENDING' ? 1 : 0) - (a.mpp_status === 'PENDING' ? 1 : 0));
    }, [positions, pendingOnly, selectedBroker, selectedUser, selectedTradeType, selectedProduct, selectedPnlStatus, debouncedSearchQuery]);

    /* Reset to page 1 on filter change */
    useEffect(() => { setCurrentPage(1); }, [searchQuery, pendingOnly, selectedBroker, selectedUser, selectedTradeType, selectedProduct, selectedPnlStatus]);

    /* Pagination */
    const totalPages = Math.max(1, Math.ceil(filteredPositions.length / pageSize));
    const paginatedPositions = useMemo(() => {
        const start = (currentPage - 1) * pageSize;
        return filteredPositions.slice(start, start + pageSize);
    }, [filteredPositions, currentPage, pageSize]);

    /* ── Selection handlers ── */
    const handleSelectRow = (id) => {
        const newSet = new Set(selectedIds);
        newSet.has(id) ? newSet.delete(id) : newSet.add(id);
        setSelectedIds(newSet);
    };

    const selectablePagePositions = paginatedPositions.filter(p => p.mpp_status !== 'PENDING');
    const isAllPageSelected = selectablePagePositions.length > 0 && selectablePagePositions.every(p => selectedIds.has(p.id));

    const handleSelectAllPage = (e) => {
        const newSet = new Set(selectedIds);
        if (e.target.checked) {
            selectablePagePositions.forEach(p => newSet.add(p.id));
        } else {
            paginatedPositions.forEach(p => newSet.delete(p.id));
        }
        setSelectedIds(newSet);
    };

    const handleCancelSelection = () => setSelectedIds(new Set());

    /* ── Close / Close-All ── */
    const handleCloseAction = () => {
        if (selectedIds.size > 0) {
            const selectedRows = positions.filter(p => selectedIds.has(p.id));
            const targetPositions = selectedRows.filter(p => p.mpp_status !== 'PENDING');
            if (targetPositions.length === 0) {
                addToast("Selected position(s) already have active pending MPP orders.", "info");
                return;
            }
            const count = targetPositions.length;
            const hasMpp = targetPositions.some(p => p.mpp_eligible);
            setModalConfig({
                title: hasMpp ? "Confirm Exit (MPP Limit / Market)" : "Confirm Market Exit",
                positions: targetPositions,
                message: hasMpp
                    ? `Are you sure you want to exit ${count} selected position${count > 1 ? 's' : ''}?\n\nEligible option positions will place async MPP Limit @ LTP orders (auto-chasing until filled); others will exit at Market.`
                    : `Are you sure you want to Market Exit ${count} selected position${count > 1 ? 's' : ''}?\n\nThis will instantly submit Market orders to the respective broker(s) to close these positions.`,
                onConfirm: () => executeExit(targetPositions),
                onCancel: () => setModalConfig(null)
            });
        } else {
            const targetPositions = filteredPositions.filter(p => p.mpp_status !== 'PENDING');
            if (targetPositions.length === 0) {
                addToast(filteredPositions.length > 0 ? "All displayed positions already have active pending MPP orders." : "No running positions available to close.", "info");
                return;
            }
            const count = targetPositions.length;
            const hasMpp = targetPositions.some(p => p.mpp_eligible);
            setModalConfig({
                title: "Confirm Close All Positions",
                positions: targetPositions,
                message: hasMpp
                    ? `⚠️ WARNING: Are you sure you want to exit ALL ${count} actionable displayed position${count > 1 ? 's' : ''}?\n\nEligible option positions will place async MPP Limit @ LTP orders; remaining positions will exit immediately at Market.`
                    : `⚠️ WARNING: Are you sure you want to Market Exit ALL ${count} currently displayed position${count > 1 ? 's' : ''}?\n\nThis will immediately place Market orders across all brokers to flatten these positions.`,
                onConfirm: () => executeExit(targetPositions),
                onCancel: () => setModalConfig(null)
            });
        }
    };

    const executeExit = async (positionsToExit) => {
        setModalConfig(null);
        setIsExiting(true);
        try {
            const res = await fetchWithTimeout('/api/exit', {
                timeout: 30000,
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ positions: positionsToExit })
            });
            if (res.ok) {
                const data = await res.json();
                setSelectedIds(new Set());
                addToast(data.message || `Processed exit for ${positionsToExit.length} position(s)`, "success");
                if (data.results && data.results.length > 0) {
                    const exitedIds = new Set();
                    const exitedFallbackKeys = new Set();
                    const pendingByKey = new Map();
                    data.results.forEach(r => {
                        if (r.success && r.status === "PENDING") {
                            addToast(`⏳ ${r.broker} - ${r.symbol}: ${r.message || `MPP Limit @ ₹${Number(r.limit_price || 0).toFixed(2)}`}`, 'info');
                            pendingByKey.set(`${r.broker}:${r.client_id || ''}:${r.symbol}`, r);
                        } else if (r.success) {
                            addToast(`✅ ${r.broker} - ${r.symbol}: Placed successfully`, 'success');
                            if (r.id) {
                                exitedIds.add(r.id);
                            } else {
                                exitedFallbackKeys.add(`${r.broker}:${r.client_id || ''}:${r.symbol}`);
                            }
                        } else {
                            addToast(`❌ ${r.broker} - ${r.symbol} Failed: ${r.message}`, 'error');
                        }
                    });
                    if (exitedIds.size > 0 || exitedFallbackKeys.size > 0 || pendingByKey.size > 0) {
                        setPositions(prev => prev
                            .filter(p => !exitedIds.has(p.id) && !exitedFallbackKeys.has(`${p.broker}:${p.client_id || ''}:${p.symbol}`))
                            .map(p => {
                                const pend = pendingByKey.get(`${p.broker}:${p.client_id || ''}:${p.symbol}`);
                                return pend ? {
                                    ...p,
                                    mpp_status: 'PENDING',
                                    broker_order_id: pend.broker_order_id || '',
                                    limit_price: pend.limit_price || p.ltp,
                                    order_mode: pend.order_mode || 'LIMIT',
                                    auto_chase: pend.auto_chase !== false,
                                } : p;
                            })
                        );
                        if (pendingByKey.size > 0) {
                            fetchPendingMpp();
                        }
                    }
                }
            } else {
                addToast("Failed to dispatch exit commands (Server Error).", "error");
            }
        } catch (err) {
            if (err.name === "AbortError") {
                addToast("Execution timed out (30s)!", "error");
            } else {
                addToast("Error communicating with server.", "error");
            }
        } finally {
            setIsExiting(false);
        }
    };

    /* ══════════════════════════════════════
       EXECUTED TAB STATE
       ══════════════════════════════════════ */
    const [executedPositions, setExecutedPositions] = useState([]);
    const [executedLoading, setExecutedLoading] = useState(false);
    const [availableDates, setAvailableDates] = useState([]);

    const todayISO = useMemo(() => new Date().toISOString().split('T')[0], []);
    const defaultFromISO = useMemo(() => {
        const d = new Date();
        d.setDate(d.getDate() - 7);
        return d.toISOString().split('T')[0];
    }, []);

    const [fromDate, setFromDate] = useState(defaultFromISO);
    const [toDate, setToDate] = useState(todayISO);
    const [executedSearchQuery, setExecutedSearchQuery] = useState('');
    const debouncedExecutedSearchQuery = useDebounce(executedSearchQuery, 500);
    const [executedBroker, setExecutedBroker] = useState('ALL');
    const [executedUser, setExecutedUser] = useState('ALL');
    const [executedTradeType, setExecutedTradeType] = useState('ALL');
    const [executedPage, setExecutedPage] = useState(1);

    /* Date dropdown options */
    const dateOptions = useMemo(() => {
        const map = new Map();
        const today = new Date();
        for (let i = 0; i < 30; i++) {
            const d = new Date(today);
            d.setDate(today.getDate() - i);
            const iso = d.toISOString().split('T')[0];
            const label = d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
            map.set(iso, i === 0 ? `Today (${label})` : i === 1 ? `Yesterday (${label})` : label);
        }
        availableDates.forEach(dt => { if (!map.has(dt)) map.set(dt, dt); });
        return Array.from(map.entries()).map(([value, label]) => ({ value, label }));
    }, [availableDates]);

    /* Fetch available dates */
    useEffect(() => {
        fetch('/api/exited/dates')
            .then(res => res.ok ? res.json() : [])
            .then(data => { if (Array.isArray(data) && data.length > 0) setAvailableDates(data); })
            .catch(() => { });
    }, []);

    /* Fetch executed positions */
    const fetchExecutedPositions = async () => {
        setExecutedLoading(true);
        try {
            const params = new URLSearchParams();
            if (fromDate) params.append('from_date', fromDate);
            if (toDate) params.append('to_date', toDate);
            if (executedBroker !== 'ALL') params.append('broker', executedBroker);
            if (executedUser !== 'ALL') params.append('client_id', executedUser);

            const res = await fetchWithTimeout(`/api/exited?${params.toString()}`, { timeout: 30000 });
            if (res.ok) {
                const data = await res.json();
                setExecutedPositions((data.data || []).filter(p => p && p.broker && !p.broker.toUpperCase().includes('FAKE')));
            }
        } catch (err) {
            console.error("Failed to fetch executed positions:", err);
            if (err.name === "AbortError") {
                addToast("Fetch executed positions timed out", "error");
            } else {
                addToast("Failed to fetch executed positions", "error");
            }
        } finally {
            setExecutedLoading(false);
        }
    };

    /* Export to CSV */
    const exportToCSV = async () => {
        if (!filteredExecutedPositions || filteredExecutedPositions.length === 0) {
            addToast("No data to export", "warning");
            return;
        }
        setIsExporting(true);
        await new Promise(resolve => setTimeout(resolve, 100));
        try {
            const headers = ["USERID", "BROKER", "INSTRUMENT", "EXCHANGE", "PRODUCT", "BUY/SELL", "QUANTITY", "ENTRY PRICE", "EXIT PRICE", "PNL", "EXITED AT"];
            const csvRows = [headers.join(",")];
            filteredExecutedPositions.forEach(pos => {
                const side = (pos.transaction_type || pos.transaction || (pos.quantity > 0 ? 'BUY' : 'SELL')).toUpperCase();
                const exitDateStr = pos.exited_at ? new Date(pos.exited_at).toLocaleString('en-GB') : 'N/A';
                const row = [
                    getDisplayUsername(pos),
                    pos.broker || "",
                    pos.symbol || "",
                    pos.exchange || "",
                    getDisplayProduct(getPositionProduct(pos)),
                    side,
                    pos.quantity || 0,
                    (pos.avg_price || 0).toFixed(2),
                    (pos.exit_price || 0).toFixed(2),
                    (pos.pnl || 0).toFixed(2),
                    `"${exitDateStr}"`
                ];
                csvRows.push(row.join(","));
            });
            const csvString = csvRows.join("\n");
            const blob = new Blob([csvString], { type: "text/csv;charset=utf-8;" });
            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.setAttribute("href", url);
            link.setAttribute("download", `drmt_executed_orders_${new Date().toISOString().split('T')[0]}.csv`);
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            addToast(`Exported ${filteredExecutedPositions.length} positions to CSV`, "success");
        } finally {
            setIsExporting(false);
        }
    };

    useEffect(() => {
        if (activeTab === 'executed') fetchExecutedPositions();
    }, [activeTab, fromDate, toDate, executedBroker, executedUser]);

    /* Filter executed positions */
    const filteredExecutedPositions = useMemo(() => {
        return executedPositions.filter(pos => {
            if (executedTradeType !== 'ALL') {
                const side = (pos.transaction_type || pos.transaction || (pos.quantity > 0 ? 'BUY' : 'SELL')).toUpperCase();
                if (side !== executedTradeType) return false;
            }
            if (debouncedExecutedSearchQuery.trim() !== '') {
                const q = debouncedExecutedSearchQuery.toLowerCase().trim();
                const matchSymbol = (pos.symbol || '').toLowerCase().includes(q);
                const matchClient = (getDisplayUsername(pos) + ' ' + (pos.client_id || '')).toLowerCase().includes(q);
                const matchBroker = (pos.broker || '').toLowerCase().includes(q);
                const matchExchange = (pos.exchange || '').toLowerCase().includes(q);
                const matchToken = (pos.token || '').toLowerCase().includes(q);
                if (!matchSymbol && !matchClient && !matchBroker && !matchExchange && !matchToken) return false;
            }
            return true;
        });
    }, [executedPositions, executedTradeType, debouncedExecutedSearchQuery]);

    useEffect(() => { setExecutedPage(1); }, [executedSearchQuery, executedTradeType, fromDate, toDate, executedBroker, executedUser]);

    const totalExecutedPages = Math.max(1, Math.ceil(filteredExecutedPositions.length / pageSize));
    const paginatedExecutedPositions = useMemo(() => {
        const start = (executedPage - 1) * pageSize;
        return filteredExecutedPositions.slice(start, start + pageSize);
    }, [filteredExecutedPositions, executedPage, pageSize]);

    /* Executed dropdown lists */
    const executedBrokersList = useMemo(() => {
        const set = new Set();
        executedPositions.forEach(p => { if (p.broker) set.add(p.broker); });
        brokersList.forEach(b => set.add(b));
        return Array.from(set).sort();
    }, [executedPositions, brokersList]);

    const executedUsersList = useMemo(() => {
        const set = new Set();
        executedPositions.forEach(p => {
            const u = getDisplayUsername(p);
            if (u) set.add(u);
        });
        usersList.forEach(u => set.add(u));
        return Array.from(set).sort();
    }, [executedPositions, usersList]);

    const adminInitial = (user?.username || 'A').charAt(0).toUpperCase();

    /* ══════════════════════════════════════
       RENDER
       ══════════════════════════════════════ */
    return (
        <div className="app-layout">

            {/* ── Toast Notifications ── */}
            <div className="toast-container">
                {toasts.map(t => (
                    <div key={t.id} className={`toast toast-${t.type}`}>{t.message}</div>
                ))}
            </div>

            {/* ── Draggable Confirmation Modal ── */}
            {modalConfig && (
                <DraggableConfirmationModal modalConfig={modalConfig} />
            )}

            {/* ── Draggable Edit MPP Limit Order Modal ── */}
            {editMppOrder && (
                <DraggableEditMppModal
                    order={editMppOrder}
                    livePosition={positions.find(p => buildMppPositionKey(p) === buildMppPositionKey(editMppOrder)) || editMppOrder}
                    busy={mppBusyKey === (editMppOrder.broker_order_id || buildMppPositionKey(editMppOrder))}
                    onClose={() => setEditMppOrder(null)}
                    onSave={handleSaveMppLimit}
                    onCancelOrder={handleCancelMppOrder}
                />
            )}

            {/* ══════════════════════════════════
                TOP NAVIGATION BAR
                ══════════════════════════════════ */}
            <header className="top-nav">
                <div className="nav-left">
                    {/* <h1 className="brand-title">DRMT<br />Dashboard</h1> */}
                    <h1 className="brand-title">DRMT </h1>
                    <div className="nav-last-sync">
                        <span className="sync-label">Last Sync:</span>
                        <span className="sync-time">{lastSync || 'Waiting...'}</span>
                    </div>
                </div>

                <div className="nav-status-group">
                    <div className={`nav-connection-pill ${wsConnected ? 'connected' : 'disconnected'}`}>
                        <span className={`live-dot ${wsConnected ? 'connected' : 'disconnected'}`} />
                        <span className="pill-text">{wsConnected ? 'Connected (Live)' : 'Disconnected'}</span>
                    </div>

                    <ServerHealthMonitor />
                </div>

                <div className="nav-right">
                    <button
                        className="btn-refresh-creds"
                        title="Refresh Credentials"
                        disabled={isRefreshingCreds}
                        onClick={async (e) => {
                            e.currentTarget.disabled = true;
                            setIsRefreshingCreds(true);
                            window.dispatchEvent(new CustomEvent('drmt_refresh_credentials_clicked'));
                            try {
                                const res = await fetchWithTimeout("/api/credentials/refresh", { method: "POST" });
                                const data = await res.json();
                                addToast(data.message || "Credentials Refreshed", "success");
                            } catch (e) {
                                addToast("Refresh failed", "error");
                            } finally {
                                setIsRefreshingCreds(false);
                            }
                        }}
                    >
                        <svg className={`refresh-icon ${isRefreshingCreds ? 'spinning' : ''}`} width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                            <path d="M21.5 2v6h-6M2.5 22v-6h6M2 11.5a10 10 0 0 1 18.8-4.3M22 12.5a10 10 0 0 1-18.8 4.3" />
                        </svg>
                        <div className="btn-text-stacked">
                            <span>Refresh</span>
                            <span>Credentials</span>
                        </div>
                    </button>

                    <div className="nav-divider" />

                    <button
                        className="icon-btn"
                        onClick={() => setTheme(t => t === 'dark' ? 'light' : 'dark')}
                        title="Toggle Light/Dark Mode"
                    >
                        {theme === 'dark' ? (
                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                                <circle cx="12" cy="12" r="5" />
                                <line x1="12" y1="1" x2="12" y2="3" />
                                <line x1="12" y1="21" x2="12" y2="23" />
                                <line x1="4.22" y1="4.22" x2="5.64" y2="5.64" />
                                <line x1="18.36" y1="18.36" x2="19.78" y2="19.78" />
                                <line x1="1" y1="12" x2="3" y2="12" />
                                <line x1="21" y1="12" x2="23" y2="12" />
                                <line x1="4.22" y1="19.78" x2="5.64" y2="18.36" />
                                <line x1="18.36" y1="5.64" x2="19.78" y2="4.22" />
                            </svg>
                        ) : (
                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                                <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
                            </svg>
                        )}
                    </button>

                    <div style={{ position: 'relative', zIndex: 200, height: '36px', display: 'flex', alignItems: 'center' }}>
                        <ActionLogWidget />
                    </div>

                    <div className="avatar-circle" title={`Logged in as ${user.username}`}>{adminInitial}</div>

                    <button
                        className="btn-signout"
                        disabled={isActionLocked}
                        onClick={async () => { setIsLoggingOut(true); await handleLogout(); setIsLoggingOut(false); }}
                        title="Sign Out"
                    >
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                            <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
                            <polyline points="16 17 21 12 16 7" />
                            <line x1="21" y1="12" x2="9" y2="12" />
                        </svg>
                        <div className="btn-text-stacked">
                            <span>Sign</span>
                            <span>Out</span>
                        </div>
                    </button>
                </div>
            </header>

            {/* ══════════════════════════════════
                MAIN CONTENT
                ══════════════════════════════════ */}
            <main className="main-content">
                {/* LIVE METRICS STRIP (Visible in both tabs) */}
                {(() => {
                    const totalPnl = positions.reduce((s, p) => s + (p.pnl || 0), 0);
                    const inProfit = positions.filter(p => (p.pnl || 0) > 0).length;
                    const inLoss = positions.filter(p => (p.pnl || 0) < 0).length;
                    const totalAccounts = new Set(positions.map(p => p.client_id || getDisplayUsername(p)).filter(Boolean)).size;
                    const pnlCls = totalPnl > 0 ? 'positive' : (totalPnl < 0 ? 'negative' : 'neutral');
                    return (
                        <div className="metrics-strip-container">
                            <div className="metric-strip-item">
                                <span className="metric-strip-label">Total Account:</span>
                                <span className="metric-strip-value neutral">{totalAccounts}</span>
                            </div>
                            <div className="metric-strip-item">
                                <span className="metric-strip-label">Open Positions:</span>
                                <span className="metric-strip-value neutral">{positions.length}</span>
                            </div>
                            <div className="metric-strip-item">
                                <span className="metric-strip-label">Total P&L:</span>
                                <span className={`metric-strip-value tabular ${pnlCls}`}>
                                    {totalPnl > 0 ? '+' : ''}{totalPnl.toFixed(2)}
                                </span>
                            </div>
                            <div className="metric-strip-item">
                                <span className="metric-strip-label">In Profit:</span>
                                <span className="metric-strip-value tabular positive">{inProfit}</span>
                            </div>
                            <div className="metric-strip-item">
                                <span className="metric-strip-label">In Loss:</span>
                                <span className="metric-strip-value tabular negative">{inLoss}</span>
                            </div>
                            <div
                                className={`metric-strip-item ${mergedPendingMpp.length > 0 ? 'metric-strip-clickable' : ''} ${pendingOnly ? 'metric-strip-active' : ''}`}
                                title={mergedPendingMpp.length > 0 ? (pendingOnly ? 'Click to show all Running positions' : 'Click to filter pending MPP orders') : 'Pending MPP orders'}
                                onClick={() => {
                                    if (mergedPendingMpp.length > 0 || pendingOnly) {
                                        setActiveTab('running');
                                        setPendingOnly(v => !v);
                                    }
                                }}
                            >
                                <span className="metric-strip-label">Pending Orders:</span>
                                <span className={`metric-strip-value tabular ${mergedPendingMpp.length > 0 ? 'warning' : 'neutral'}`}>
                                    {mergedPendingMpp.length}
                                </span>
                            </div>
                        </div>
                    );
                })()}




                {/* ══ RUNNING TAB ══ */}
                {activeTab === 'running' ? (
                    <>


                        {/* Unified Control Bar */}
                        <div className="control-bar" data-aos="fade-up" data-aos-delay="200">
                            <div className="tabs-group">
                                <button
                                    className={`tab-btn ${activeTab === 'running' ? 'active' : ''}`}
                                    onClick={() => !isActionLocked && setActiveTab('running')}
                                    disabled={isActionLocked}
                                >
                                    Running
                                </button>
                                <button
                                    className={`tab-btn ${activeTab === 'executed' ? 'active' : ''}`}
                                    onClick={() => !isActionLocked && setActiveTab('executed')}
                                    disabled={isActionLocked}
                                >
                                    Executed
                                </button>
                            </div>

                            <div className="filters-group">
                                <div className="search-wrapper">
                                    <svg className="search-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                                        <circle cx="11" cy="11" r="8" />
                                        <line x1="21" y1="21" x2="16.65" y2="16.65" />
                                    </svg>
                                    <input
                                        type="text"
                                        className="filter-input"
                                        placeholder="Search instrument..."
                                        value={searchQuery}
                                        onChange={e => setSearchQuery(e.target.value)}
                                        disabled={isActionLocked}
                                    />
                                </div>

                                <CustomFilterDropdown
                                    label="All Brokers"
                                    options={[
                                        { value: 'ALL', label: 'All Brokers' },
                                        ...brokersList.map(b => ({ value: b, label: b }))
                                    ]}
                                    value={selectedBroker}
                                    onChange={setSelectedBroker}
                                    disabled={isActionLocked}
                                />

                                <CustomFilterDropdown
                                    label="All Users"
                                    options={[
                                        { value: 'ALL', label: 'All Users' },
                                        ...usersList.map(u => ({ value: u, label: u }))
                                    ]}
                                    value={selectedUser}
                                    onChange={setSelectedUser}
                                    disabled={isActionLocked}
                                />

                                {/* <CustomFilterDropdown
                                    label="All Trade Types"
                                    options={[
                                        { value: 'ALL', label: 'All Trade Types' },
                                        { value: 'BUY', label: 'BUY' },
                                        { value: 'SELL', label: 'SELL' }
                                    ]}
                                    value={selectedTradeType}
                                    onChange={setSelectedTradeType}
                                    disabled={isActionLocked}
                                /> */}

                                <CustomFilterDropdown
                                    label="All Product"
                                    options={[
                                        { value: 'INTRADAY', label: 'Intraday' },
                                        { value: 'HOLDING', label: 'Holding' }
                                    ]}
                                    value={selectedProduct}
                                    onChange={setSelectedProduct}
                                    disabled={isActionLocked}
                                />

                                <CustomFilterDropdown
                                    label="P&L Status"
                                    options={[
                                        { value: 'BOTH', label: 'Both' },
                                        { value: 'GAINER', label: 'Gainer' },
                                        { value: 'LOSER', label: 'Loser' }
                                    ]}
                                    value={selectedPnlStatus}
                                    onChange={setSelectedPnlStatus}
                                    disabled={isActionLocked}
                                />
                            </div>
                        </div>

                        {/* Monitor Container */}
                        <div className="monitor-container" data-aos="fade-up" data-aos-delay="250">
                            <div className="table-meta-bar">
                                <div className="table-meta-left" style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                                    <div className="positions-count-text">
                                        Showing <strong>{paginatedPositions.length}</strong> of {filteredPositions.length} positions
                                    </div>
                                    <button
                                        className="btn-close-action"
                                        onClick={handleCloseAction}
                                        disabled={isActionLocked || (filteredPositions.length === 0 && selectedIds.size === 0)}
                                    >
                                        {isExiting
                                            ? 'Dispatching...'
                                            : (selectedIds.size > 0 ? `Close Selected (${selectedIds.size})` : 'Close All')
                                        }
                                    </button>
                                    <button
                                        className="btn-cancel-action"
                                        onClick={handleCancelSelection}
                                        disabled={isActionLocked || selectedIds.size === 0}
                                    >
                                        Clear Selection
                                    </button>
                                    {pendingOnly && (
                                        <button
                                            type="button"
                                            className="btn-cancel-action"
                                            onClick={() => setPendingOnly(false)}
                                        >
                                            Show All Running
                                        </button>
                                    )}
                                </div>
                                <div className="pagination-controls">
                                    <button className="page-nav-btn" onClick={() => setCurrentPage(p => Math.max(1, p - 1))} disabled={currentPage <= 1}>&lt;</button>
                                    <span className="page-indicator">Page {currentPage} / {totalPages}</span>
                                    <button className="page-nav-btn" onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))} disabled={currentPage >= totalPages}>&gt;</button>
                                </div>
                            </div>

                            <div className="table-responsive">
                                <table className="compact-table">
                                    <thead>
                                        <tr>
                                            <th className="th-checkbox">
                                                <input type="checkbox" checked={isAllPageSelected} onChange={handleSelectAllPage} />
                                            </th>
                                            <th>User &uarr;</th>
                                            <th>Broker</th>
                                            <th>Instrument</th>
                                            <th>Exchange</th>
                                            <th>Product</th>
                                            <th>Side</th>
                                            <th className="text-right">Qty</th>
                                            <th className="text-right">Entry</th>
                                            <th className="text-right">PnL &darr;</th>
                                            <th className="text-right">LTP</th>
                                            <th className="text-center">Action</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {paginatedPositions.length === 0 ? (
                                            <tr>
                                                <td colSpan="12" className="empty-table-cell">
                                                    {positions.length === 0 ? 'No running positions found.' : 'No positions match filters.'}
                                                </td>
                                            </tr>
                                        ) : (
                                            paginatedPositions.map(pos => {
                                                const isPendingMpp = pos.mpp_status === 'PENDING';
                                                const isSelected = !isPendingMpp && selectedIds.has(pos.id);
                                                const side = (pos.transaction_type || pos.transaction || (pos.quantity > 0 ? 'BUY' : 'SELL')).toUpperCase();
                                                const pnlVal = pos.pnl || 0;
                                                const ltpVal = pos.ltp || pos.avg_price || 0;
                                                const rowMppOrder = { ...pos, position_key: buildMppPositionKey(pos) };
                                                const isRowBusy = isActionLocked || mppBusyKey === (pos.broker_order_id || rowMppOrder.position_key);

                                                return (
                                                    <tr key={pos.id} className={isSelected ? 'row-selected' : ''} onClick={e => {
                                                        if (!isPendingMpp && e.target.tagName !== 'INPUT' && e.target.tagName !== 'BUTTON') handleSelectRow(pos.id);
                                                    }}>
                                                        <td className="td-checkbox" onClick={e => e.stopPropagation()}>
                                                            <input type="checkbox" checked={isSelected} disabled={isPendingMpp} onChange={() => !isPendingMpp && handleSelectRow(pos.id)} />
                                                        </td>
                                                        <td>{getDisplayUsername(pos)}</td>
                                                        <td>{pos.broker}</td>
                                                        <td className="font-semibold">{pos.symbol}</td>
                                                        <td>{pos.exchange}</td>
                                                        <td>{getDisplayProduct(getPositionProduct(pos))}</td>
                                                        <td>
                                                            <span className={`side-badge ${side === 'BUY' ? 'side-buy' : 'side-sell'}`}>{side}</span>
                                                        </td>
                                                        <td className="text-right tabular">{pos.quantity}</td>
                                                        <td className="text-right tabular">{(pos.avg_price || 0).toFixed(2)}</td>
                                                        <td className={`text-right tabular ${pnlVal > 0 ? 'pnl-positive' : (pnlVal < 0 ? 'pnl-negative' : '')}`}
                                                            style={{ color: pnlVal > 0 ? 'var(--success, #22c55e)' : (pnlVal < 0 ? 'var(--danger, #ef4444)' : 'inherit') }}>
                                                            {pnlVal > 0 ? `+${pnlVal.toFixed(2)}` : pnlVal.toFixed(2)}
                                                        </td>
                                                        <td className="text-right tabular">{ltpVal.toFixed(2)}</td>
                                                        <td className="text-center" onClick={e => e.stopPropagation()}>
                                                            {isPendingMpp ? (
                                                                <div className="mpp-row-actions">
                                                                    <span
                                                                        className="side-badge mpp-badge-pending"
                                                                        title={`Pending MPP Order ${pos.broker_order_id || ''} (${pos.auto_chase !== false ? 'Auto-Chase' : 'Pinned'})`}
                                                                    >
                                                                        ₹{Number(pos.limit_price || ltpVal).toFixed(2)} · {pos.auto_chase !== false ? 'Auto' : 'Pin'}
                                                                    </span>
                                                                    <button
                                                                        type="button"
                                                                        className="btn-action-edit"
                                                                        disabled={isRowBusy}
                                                                        onClick={() => setEditMppOrder(rowMppOrder)}
                                                                    >
                                                                        Edit
                                                                    </button>
                                                                    <button
                                                                        type="button"
                                                                        className="btn-action-close"
                                                                        disabled={isRowBusy}
                                                                        onClick={() => handleCancelMppOrder(rowMppOrder)}
                                                                    >
                                                                        Cancel
                                                                    </button>
                                                                </div>
                                                            ) : (
                                                                <button
                                                                    className="btn-action-close"
                                                                    disabled={isActionLocked}
                                                                    title={pos.mpp_eligible ? 'Place async MPP Limit @ LTP exit order' : 'Place Market exit order'}
                                                                    onClick={e => {
                                                                        e.stopPropagation();
                                                                        setModalConfig({
                                                                            title: pos.mpp_eligible ? "Confirm MPP Limit Exit" : "Confirm Market Exit",
                                                                            positions: [pos],
                                                                            message: pos.mpp_eligible
                                                                                ? `Are you sure you want to submit an async MPP Limit exit order for ${pos.symbol} @ live LTP?\n\nDRMT will automatically chase LTP until filled, or you can edit/cancel the limit price anytime.`
                                                                                : `Are you sure you want to Market Exit this position (${pos.symbol})?\n\nThis will instantly submit a Market order to close this position.`,
                                                                            onConfirm: () => executeExit([pos]),
                                                                            onCancel: () => setModalConfig(null)
                                                                        });
                                                                    }}
                                                                >
                                                                    Close
                                                                </button>
                                                            )}
                                                        </td>
                                                    </tr>
                                                );
                                            })
                                        )}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    </>
                ) : (
                    /* ══ EXECUTED TAB ══ */
                    <>
                        {/* Unified Control Bar for Executed */}
                        <div className="control-bar" data-aos="fade-up" data-aos-delay="0">
                            <div className="tabs-group">
                                <button
                                    className={`tab-btn ${activeTab === 'running' ? 'active' : ''}`}
                                    onClick={() => !isActionLocked && setActiveTab('running')}
                                    disabled={isActionLocked}
                                >
                                    Running
                                </button>
                                <button
                                    className={`tab-btn ${activeTab === 'executed' ? 'active' : ''}`}
                                    onClick={() => !isActionLocked && setActiveTab('executed')}
                                    disabled={isActionLocked}
                                >
                                    Executed
                                </button>
                            </div>

                            <div className="filters-group">
                                <div className="search-wrapper">
                                    <svg className="search-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                                        <circle cx="11" cy="11" r="8" />
                                        <line x1="21" y1="21" x2="16.65" y2="16.65" />
                                    </svg>
                                    <input
                                        type="text"
                                        className="filter-input"
                                        placeholder="Search executed instrument..."
                                        value={executedSearchQuery}
                                        onChange={e => setExecutedSearchQuery(e.target.value)}
                                        disabled={isActionLocked}
                                    />
                                </div>

                                <div className="date-filter-group">
                                    <label className="filter-label">From:</label>
                                    <select className="filter-select" value={fromDate} onChange={e => setFromDate(e.target.value)}>
                                        {dateOptions.map(opt => <option key={'from_' + opt.value} value={opt.value}>{opt.label}</option>)}
                                    </select>
                                </div>

                                <div className="date-filter-group">
                                    <label className="filter-label">To:</label>
                                    <select className="filter-select" value={toDate} onChange={e => setToDate(e.target.value)}>
                                        {dateOptions.map(opt => <option key={'to_' + opt.value} value={opt.value}>{opt.label}</option>)}
                                    </select>
                                </div>

                                <CustomFilterDropdown
                                    label="All Brokers"
                                    options={[
                                        { value: 'ALL', label: 'All Brokers' },
                                        ...executedBrokersList.map(b => ({ value: b, label: b }))
                                    ]}
                                    value={executedBroker}
                                    onChange={setExecutedBroker}
                                    disabled={isActionLocked}
                                />

                                <CustomFilterDropdown
                                    label="All Users"
                                    options={[
                                        { value: 'ALL', label: 'All Users' },
                                        ...executedUsersList.map(u => ({ value: u, label: u }))
                                    ]}
                                    value={executedUser}
                                    onChange={setExecutedUser}
                                    disabled={isActionLocked}
                                />

                                {/* <CustomFilterDropdown
                                    label="All Trade Types"
                                    options={[
                                        { value: 'ALL', label: 'All Trade Types' },
                                        { value: 'BUY', label: 'BUY' },
                                        { value: 'SELL', label: 'SELL' }
                                    ]}
                                    value={executedTradeType}
                                    onChange={setExecutedTradeType}
                                    disabled={isActionLocked}
                                /> */}



                            </div>


                        </div>

                        {/* Monitor Container Executed */}
                        <div className="monitor-container" data-aos="fade-up" data-aos-delay="100">
                            <div className="table-meta-bar">
                                <div className="positions-count-text">
                                    {executedLoading ? (
                                        <span>Loading executed positions...</span>
                                    ) : (
                                        <span>Showing <strong>{paginatedExecutedPositions.length}</strong> of {filteredExecutedPositions.length} executed positions</span>
                                    )}
                                </div>
                                <div className="table-meta-right" style={{ display: 'flex', alignItems: 'center', gap: '24px' }}>
                                    <div className="actions-group" style={{ display: 'flex', gap: '8px' }}>
                                        <button className="btn-outline" onClick={fetchExecutedPositions} title="Refresh Executed Positions">
                                            🔄 Refresh
                                        </button>
                                        <button className="btn-outline" onClick={exportToCSV} title="Export CSV" style={{ borderColor: 'var(--success)', color: 'var(--success)' }}>
                                            ⬇ Export CSV
                                        </button>
                                    </div>
                                    <div className="pagination-controls">
                                        <button className="page-nav-btn" onClick={() => setExecutedPage(p => Math.max(1, p - 1))} disabled={executedPage <= 1}>&lt;</button>
                                        <span className="page-indicator">Page {executedPage} / {totalExecutedPages}</span>
                                        <button className="page-nav-btn" onClick={() => setExecutedPage(p => Math.min(totalExecutedPages, p + 1))} disabled={executedPage >= totalExecutedPages}>&gt;</button>
                                    </div>
                                </div>
                            </div>

                            <div className="table-responsive">
                                <table className="compact-table">
                                    <thead>
                                        <tr>
                                            <th>User &uarr;</th>
                                            <th>Broker</th>
                                            <th>Instrument</th>
                                            <th>Exchange</th>
                                            <th>Product</th>
                                            <th>Side</th>
                                            <th className="text-right">Qty</th>
                                            <th className="text-right">Entry</th>
                                            <th className="text-right">Exit Price</th>
                                            <th className="text-right">PnL &darr;</th>
                                            <th>Exited At</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {executedLoading ? (
                                            <tr>
                                                <td colSpan="11" className="empty-table-cell">Loading executed positions from database...</td>
                                            </tr>
                                        ) : paginatedExecutedPositions.length === 0 ? (
                                            <tr>
                                                <td colSpan="11" className="empty-table-cell">No successful exits found for the selected date range.</td>
                                            </tr>
                                        ) : (
                                            paginatedExecutedPositions.map(pos => {
                                                const side = (pos.transaction_type || pos.transaction || (pos.quantity > 0 ? 'BUY' : 'SELL')).toUpperCase();
                                                const pnlVal = pos.pnl || 0;
                                                const exitDateStr = pos.exited_at ? new Date(pos.exited_at).toLocaleString('en-GB', {
                                                    day: '2-digit', month: 'short', year: 'numeric',
                                                    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true
                                                }) : 'N/A';

                                                return (
                                                    <tr key={'exec_' + pos.id}>
                                                        <td>{getDisplayUsername(pos)}</td>
                                                        <td>{pos.broker}</td>
                                                        <td className="font-semibold">{pos.symbol}</td>
                                                        <td>{pos.exchange}</td>
                                                        <td>{getDisplayProduct(getPositionProduct(pos))}</td>
                                                        <td>
                                                            <span className={`side-badge ${side === 'BUY' ? 'side-buy' : 'side-sell'}`}>{side}</span>
                                                        </td>
                                                        <td className="text-right tabular">{pos.quantity}</td>
                                                        <td className="text-right tabular">{(pos.avg_price || 0).toFixed(2)}</td>
                                                        <td className="text-right tabular">{(pos.exit_price || 0).toFixed(2)}</td>
                                                        <td className={`text-right tabular ${pnlVal > 0 ? 'pnl-positive' : (pnlVal < 0 ? 'pnl-negative' : '')}`}
                                                            style={{ color: pnlVal > 0 ? 'var(--success, #22c55e)' : (pnlVal < 0 ? 'var(--danger, #ef4444)' : 'inherit') }}>
                                                            {pnlVal > 0 ? `+${pnlVal.toFixed(2)}` : pnlVal.toFixed(2)}
                                                        </td>
                                                        <td className="tabular">{exitDateStr}</td>
                                                    </tr>
                                                );
                                            })
                                        )}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    </>
                )}
            </main>
        </div>
    );
}

/* ═══════════════════════════════════════════
   BOOTSTRAP
   ═══════════════════════════════════════════ */
const root = ReactDOM.createRoot(document.getElementById('root'));
root.render(<App />);
