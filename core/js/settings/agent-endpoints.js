// Agent endpoint registry management: multiple inference endpoints for Eva
// agents. Eva probes each endpoint and routes coding agents, review work and
// background goal tasks per role (the CESAR lane matrix). Endpoints whose
// label or id names a lane (local / 3080 / 2060) set routing preference.
var _agentEndpointsState = { endpoints: [], routing: null, notes: [], loaded: false };

function agentEndpointStatusClass(status) {
  if (status === 'available') return 'ok';
  if (!status || status === 'disabled') return '';
  return 'warn';
}

function renderAgentEndpointRouting() {
  var host = document.getElementById('agentEndpointRouting');
  if (!host) return;
  var routing = _agentEndpointsState.routing;
  var notes = _agentEndpointsState.notes || [];
  if (!routing || !Object.keys(routing).length) {
    host.innerHTML = '';
    return;
  }
  var roleLabels = { production: 'Coding agents', assurance: 'Review agents', backburner: 'Background goal work' };
  var html = '<p class="auth-note" style="margin-top:8px"><strong>Eva\'s current routing:</strong></p><ul style="margin:4px 0 0 18px;padding:0">';
  Object.keys(routing).forEach(function(role) {
    var choice = routing[role] || {};
    var label = roleLabels[role] || role;
    if (!choice.endpoint_id) {
      html += '<li>' + agentEndpointEscape(label) + ': <em>none available</em>' +
        (choice.reason ? ' (' + agentEndpointEscape(choice.reason) + ')' : '') + '</li>';
      return;
    }
    html += '<li>' + agentEndpointEscape(label) + ': ' + agentEndpointEscape(choice.label) +
      (choice.substituted ? ' <em>(stand-in: ' + agentEndpointEscape(choice.reason) + ')</em>' : '') + '</li>';
  });
  html += '</ul>';
  if (notes.length) {
    html += '<p class="auth-note" style="margin-top:4px">' + notes.map(agentEndpointEscape).join('<br>') + '</p>';
  }
  host.innerHTML = html;
}

function renderAgentEndpoints() {
  var host = document.getElementById('agentEndpointList');
  if (!host) return;
  host.innerHTML = '';
  _agentEndpointsState.endpoints.forEach(function(endpoint) {
    var row = document.createElement('div');
    row.className = 'agent-endpoint-row';
    row.setAttribute('data-endpoint-id', endpoint.id || '');
    row.style.cssText = 'border:1px solid rgba(127,127,127,.35);border-radius:6px;padding:6px;margin-top:6px';
    var statusLine = endpoint.status
      ? '<span class="agent-endpoint-status" data-role="status" style="font-size:.85em"> ' + agentEndpointEscape(endpoint.status) + '</span>'
      : '<span data-role="status" style="font-size:.85em"></span>';
    row.innerHTML =
      '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">' +
      '<input data-field="label" placeholder="Label (e.g. local 5070 box)" style="flex:2;min-width:140px" maxlength="80">' +
      '<input data-field="base_url" placeholder="http://192.168.1.10:8080/v1" style="flex:2;min-width:160px" maxlength="500">' +
      '</div>' +
      '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:4px">' +
      '<input data-field="model" placeholder="Model name" style="flex:2;min-width:140px" maxlength="240">' +
      '<input data-field="api_key" type="password" placeholder="' + (endpoint.has_api_key ? 'API key saved — enter to replace' : 'API key (optional)') + '" autocomplete="off" style="flex:1;min-width:110px">' +
      '<input data-field="lane" placeholder="Lane (optional)" style="width:90px" maxlength="40">' +
      '<label style="display:flex;gap:4px;align-items:center;white-space:nowrap"><input type="checkbox" data-field="enabled"' + (endpoint.enabled === false ? '' : ' checked') + '> on</label>' +
      '<button type="button" data-action="remove" title="Remove endpoint">&#x2715;</button>' +
      statusLine +
      '</div>';
    row.querySelector('[data-field="label"]').value = endpoint.label || '';
    row.querySelector('[data-field="base_url"]').value = endpoint.base_url || '';
    row.querySelector('[data-field="model"]').value = endpoint.model || '';
    row.querySelector('[data-field="lane"]').value = endpoint.lane || '';
    row.querySelector('[data-action="remove"]').addEventListener('click', function() {
      row.remove();
    });
    host.appendChild(row);
  });
}

function collectAgentEndpoints() {
  var host = document.getElementById('agentEndpointList');
  if (!host) return [];
  var rows = host.querySelectorAll('.agent-endpoint-row');
  var endpoints = [];
  rows.forEach(function(row) {
    function value(field) {
      var input = row.querySelector('[data-field="' + field + '"]');
      return input ? input.value.trim() : '';
    }
    var enabledInput = row.querySelector('[data-field="enabled"]');
    var endpoint = {
      id: row.getAttribute('data-endpoint-id') || '',
      label: value('label'),
      base_url: value('base_url'),
      model: value('model'),
      api_key: value('api_key'),
      lane: value('lane'),
      enabled: !!(enabledInput && enabledInput.checked)
    };
    if (!endpoint.id) delete endpoint.id;
    if (!endpoint.api_key) delete endpoint.api_key;
    endpoints.push(endpoint);
  });
  return endpoints;
}

function setAgentEndpointStatus(text, kind) {
  var host = document.getElementById('agentEndpointStatus');
  if (!host) return;
  host.textContent = text || '';
  host.style.color = kind === 'error' ? '#e05c5c' : (kind === 'ok' ? '' : '');
}

async function saveAgentEndpoints() {
  setAgentEndpointStatus('Saving…', '');
  try {
    var data = await backgroundBridgeRequest('/v1/agent-endpoints', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoints: collectAgentEndpoints() })
    });
    _agentEndpointsState.endpoints = data.endpoints || [];
    _agentEndpointsState.routing = data.routing || null;
    _agentEndpointsState.notes = data.notes || [];
    renderAgentEndpoints();
    renderAgentEndpointRouting();
    setAgentEndpointStatus('Saved. Eva probed each endpoint; routing shown below.', 'ok');
  } catch (error) {
    setAgentEndpointStatus(error.message || 'Could not save agent endpoints.', 'error');
  }
}

async function testAgentEndpoints() {
  setAgentEndpointStatus('Probing endpoints…', '');
  try {
    var data = await backgroundBridgeRequest('/v1/agent-endpoints?probe=1', { method: 'GET' });
    _agentEndpointsState.endpoints = data.endpoints || [];
    _agentEndpointsState.routing = data.routing || null;
    _agentEndpointsState.notes = data.notes || [];
    renderAgentEndpoints();
    renderAgentEndpointRouting();
    setAgentEndpointStatus('Probe complete.', 'ok');
  } catch (error) {
    setAgentEndpointStatus(error.message || 'Probe failed.', 'error');
  }
}

function addAgentEndpointRow() {
  _agentEndpointsState.endpoints.push({ id: '', label: '', base_url: '', model: '', enabled: true });
  renderAgentEndpoints();
  var host = document.getElementById('agentEndpointList');
  if (host && host.lastElementChild) {
    var input = host.lastElementChild.querySelector('[data-field="label"]');
    if (input) input.focus();
  }
}

async function initAgentEndpoints() {
  var addButton = document.getElementById('btnAgentEndpointAdd');
  var saveButton = document.getElementById('btnAgentEndpointsSave');
  var testButton = document.getElementById('btnAgentEndpointsTest');
  if (addButton) addButton.addEventListener('click', addAgentEndpointRow);
  if (saveButton) saveButton.addEventListener('click', saveAgentEndpoints);
  if (testButton) testButton.addEventListener('click', testAgentEndpoints);
  if (_agentEndpointsState.loaded) return;
  _agentEndpointsState.loaded = true;
  try {
    var data = await backgroundBridgeRequest('/v1/agent-endpoints?probe=0', { method: 'GET' });
    _agentEndpointsState.endpoints = data.endpoints || [];
    renderAgentEndpoints();
    if (!_agentEndpointsState.endpoints.length) addAgentEndpointRow();
  } catch (error) {
    setAgentEndpointStatus(error.message || 'Agent endpoints unavailable.', 'error');
  }
}