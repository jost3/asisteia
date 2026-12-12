/**
 * app.js — Lógica compartida de AsisteIA
 *
 * Contiene la URL base del API, funciones de fetch reutilizables
 * y utilidades de UI (toasts, spinner, formato de fecha).
 *
 * Convención: las funciones que empiezan con _ son privadas a este módulo.
 */

// ------------------------------------------------------------------
// Configuración — cambia solo esta constante si redespliegas el backend
// ------------------------------------------------------------------
const API_URL = 'https://8lt2obaj63.execute-api.us-east-2.amazonaws.com/prod';

// ------------------------------------------------------------------
// Fecha actual en zona horaria America/Lima
// Se usa como valor por defecto en los formularios y peticiones.
// ------------------------------------------------------------------
function fechaHoyLima() {
  return new Date().toLocaleDateString('en-CA', { timeZone: 'America/Lima' });
  // en-CA produce el formato YYYY-MM-DD que espera el backend
}

// ------------------------------------------------------------------
// Fetch con manejo de errores centralizado
// Devuelve { ok: true, data } o { ok: false, status, error, raw }
// ------------------------------------------------------------------
async function apiFetch(path, options = {}) {
  const url = API_URL + path;
  try {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
    let data;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok) {
      return { ok: false, status: res.status, error: data?.error ?? 'error_http', raw: data };
    }
    return { ok: true, data };
  } catch (err) {
    return { ok: false, status: 0, error: 'red_no_disponible', raw: err.message };
  }
}

// ------------------------------------------------------------------
// Toast — aviso temporal en la esquina inferior derecha
// tipo: 'success' | 'error' | 'info' | 'warning'
// ------------------------------------------------------------------
function toast(mensaje, tipo = 'info', duracion = 4000) {
  const colores = {
    success: '#22c55e',
    error:   '#ef4444',
    warning: '#f59e0b',
    info:    '#3b82f6',
  };
  const iconos = {
    success: '✓',
    error:   '✕',
    warning: '⚠',
    info:    'ℹ',
  };

  const el = document.createElement('div');
  el.className = 'toast';
  el.style.cssText = `
    position:fixed; bottom:1.5rem; right:1.5rem; z-index:9999;
    background:${colores[tipo]}; color:#fff;
    padding:.75rem 1.25rem; border-radius:.5rem;
    font-size:.9rem; font-weight:500;
    box-shadow:0 4px 12px rgba(0,0,0,.2);
    display:flex; align-items:center; gap:.5rem;
    max-width:min(360px, 90vw);
    animation: slideIn .25s ease;
  `;
  el.innerHTML = `<span style="font-size:1.1rem">${iconos[tipo]}</span><span>${mensaje}</span>`;
  document.body.appendChild(el);
  setTimeout(() => {
    el.style.animation = 'slideOut .25s ease forwards';
    setTimeout(() => el.remove(), 250);
  }, duracion);
}

// ------------------------------------------------------------------
// Spinner de carga sobre un botón
// Devuelve función para restaurar el botón.
// ------------------------------------------------------------------
function btnCargando(btn, texto = 'Cargando…') {
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> ${texto}`;
  return () => {
    btn.disabled = false;
    btn.innerHTML = original;
  };
}

// ------------------------------------------------------------------
// Animaciones CSS globales (se inyectan una sola vez)
// ------------------------------------------------------------------
(function inyectarEstilosGlobales() {
  if (document.getElementById('_app-styles')) return;
  const style = document.createElement('style');
  style.id = '_app-styles';
  style.textContent = `
    @keyframes slideIn {
      from { opacity:0; transform:translateY(10px); }
      to   { opacity:1; transform:translateY(0); }
    }
    @keyframes slideOut {
      from { opacity:1; transform:translateY(0); }
      to   { opacity:0; transform:translateY(10px); }
    }
    .spinner {
      display:inline-block; width:14px; height:14px;
      border:2px solid rgba(255,255,255,.4);
      border-top-color:#fff; border-radius:50%;
      animation:spin .6s linear infinite;
      vertical-align:middle;
    }
    @keyframes spin { to { transform:rotate(360deg); } }
  `;
  document.head.appendChild(style);
})();
