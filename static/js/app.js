function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on') && typeof value === 'function') {
      node.addEventListener(key.slice(2), value);
    } else {
      node.setAttribute(key, value === true ? '' : value);
    }
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child);
  }
  return node;
}

async function api(path, { method = 'GET', json, form } = {}) {
  const options = { method, credentials: 'same-origin', headers: {} };
  if (json !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(json);
  } else if (form) {
    options.body = form;
  }

  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    throw new Error('Network error. Check your connection and try again.');
  }

  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    // Error responses may intentionally have an HTML body.
  }

  const isLoginCall = path.startsWith('/auth/login') || path.startsWith('/auth/verify-2fa');
  if (response.status === 401 && !isLoginCall) {
    window.location.href = '/login';
    throw new Error('Please log in.');
  }
  if (!response.ok) {
    throw new Error((data && data.error) || `Request failed (${response.status}).`);
  }
  return data;
}

function showAlert(container, message, type = 'danger') {
  container.replaceChildren(h('div', {
    class: `alert alert-${type} mb-3`,
    role: 'alert',
  }, message));
}

function clearAlert(container) {
  container.replaceChildren();
}

function setBusy(button, busy, busyLabel = 'Working…') {
  if (busy) {
    button.dataset.label = button.textContent;
    button.textContent = busyLabel;
  } else if (button.dataset.label) {
    button.textContent = button.dataset.label;
  }
  button.disabled = busy;
}

function formatDate(value) {
  return new Date(value).toLocaleString();
}

document.addEventListener('DOMContentLoaded', () => {
  const logout = document.getElementById('logout-btn');
  if (!logout) return;
  logout.addEventListener('click', async () => {
    try {
      await api('/auth/logout', { method: 'POST' });
    } catch (error) {
      // The session may already have expired.
    }
    window.location.href = '/';
  });
});
