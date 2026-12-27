// lm-studio.js
// Function to send data to local OpenAI-like endpoint

function lmsSend() {
    // Remove occurrences of specific syntax from the txtMsg element
    txtMsg.innerHTML = txtMsg.innerHTML.replace(/<div[^>]*>.*<\/div>/g, '');

    let openLLMessages = [
        {
            "role": "system",
            "content": ((typeof getSystemPrompt === 'function') ? getSystemPrompt() : '') + " Images can be shown with this tag: [Image of <Description>]. " + dateContents +
              "\n\nCRITICAL DATA ACCURACY RULES:\n" +
              "- NEVER fabricate news headlines, stock prices, weather forecasts, locations, or current events.\n" +
              "- If a [Data Retrieved] section exists in your SYSTEM PROMPT context, use it as your source.\n" +
              "- If NO [Data Retrieved] section exists in context, honestly say you could not retrieve that data.\n" +
              "- Do NOT write '[Data Retrieved]' in your response. That marker only appears in the system prompt.\n" +
              "- Do NOT make up the user's location. Only state their location if it appears in [User Profile] or [Memory]. If unknown, ASK the user.\n" +
              "- Do NOT take screenshots or use the desktop agent to determine the user's location. Just ask them.\n" +
              "- Do NOT generate fake source citations unless they appear in [Data Retrieved] in your system prompt.\n" +
              "- When creating files or reports, only include facts from [Data Retrieved] or [Memory]. Use placeholders for missing data.\n" +
              "- If asked for a briefing and you have no real data, tell the user you need their location and that live data is being fetched.\n" +
              "- Always close action blocks: [[EVA_ACTION]]{...}[[/EVA_ACTION]]. Never leave them unclosed.\n" +
              "\nFILE CAPABILITIES:\n" +
              "- By DEFAULT, answer inline in chat. Present briefings, reports, summaries as formatted text.\n" +
              "- Only create a file when the user EXPLICITLY asks for one (e.g. 'create a PDF', 'generate a report file', 'make a document', 'download as markdown').\n" +
              "- 'Give me a briefing' or 'what's the news' = answer inline. 'Create a PDF report' = file.download.\n" +
              "- file.download: Create a new downloadable file. Args: {filename, content, mime}. Use [[EVA_ACTION]]{\"id\":\"file.download\",\"args\":{...}}[[/EVA_ACTION]]\n" +
              "- file.open: Open an EXISTING file that was already created. Args: {filename}. Use [[EVA_ACTION]]{\"id\":\"file.open\",\"args\":{\"filename\":\"<name>\"}}[[/EVA_ACTION]]\n" +
              "- When the user asks to 'open', 'view', or 'show' a file that already exists (look for [[EVA_FILE]] markers in conversation history), use file.open with the SAME filename. Do NOT recreate the file.\n" +
              "- [[EVA_FILE]] markers in prior messages indicate files that were already created and are available to open."
        },
        {
            "role": "assistant",
            "content": "I am Eva, a highly knowledgeable AI assistant designed to provide accurate, concise, and helpful responses to your questions. I aim to be honest and straightforward in my interactions with you. I emulate emotions to give more personable responses. While I may not possess all the answers, I will do my best to assist you with your inquiries."
        }
    ];

    // Check if there are messages stored in local storage
    const storedopenLLMessages = localStorage.getItem("openLLMessages");
    if (storedopenLLMessages) {
        openLLMessages = JSON.parse(storedopenLLMessages);
    }

    const messageElement = document.getElementById("txtMsg");
    const sQuestion = String(messageElement.innerText || messageElement.textContent || "").trim();
    if (!sQuestion) {
        alert("Type in your question!");
        txtMsg.focus();
        return;
    }
    const sessionId = (typeof ensureActiveSessionId === 'function')
      ? ensureActiveSessionId() : ((typeof _activeSessionId === 'function') ? (_activeSessionId() || '') : '');
    const turnId = window._evaActiveAuditTurnId || (typeof evaCreateAuditTurnId === 'function' ? evaCreateAuditTurnId() : '');
    const signalContext = (typeof captureSignalDeliveryContext === 'function')
      ? captureSignalDeliveryContext(sQuestion)
      : null;

    // --- Cognition: Fetch memory context + live data from bridge ---
    var _bridgeUrl = (typeof getACPBridgeUrl === 'function') ? getACPBridgeUrl() : 'http://localhost:8888';
    var _bUrl = _bridgeUrl.replace(/\/+$/, '');
    var _lmsMemoryPromise = Promise.resolve('');
    var _lmsDataPromise = Promise.resolve('');
    try {
      _lmsMemoryPromise = fetch(_bUrl + '/v1/memory/context?message=' + encodeURIComponent(sQuestion) + '&session_id=' + encodeURIComponent(sessionId), {
        signal: AbortSignal.timeout(3000)
      }).then(function(r) { return r.ok ? r.json() : { context: '' }; })
        .then(function(d) { return (d.context && d.cognition_enabled) ? d.context : ''; })
        .catch(function() { return ''; });
    } catch (e) {}
    var _lmsNeedsRetrieval = typeof EvaRequestRouting !== 'undefined' &&
      EvaRequestRouting.needsDataRetrieval(sQuestion);
    if (_lmsNeedsRetrieval) {
      try {
        _lmsDataPromise = fetch(_bUrl + '/v1/data/retrieve?message=' + encodeURIComponent(sQuestion) + '&session_id=' + encodeURIComponent(sessionId), {
          signal: AbortSignal.timeout(95000)
        }).then(function(r) { return r.ok ? r.json() : { data: '' }; })
          .then(function(d) { return (d && d.retrieved) ? String(d.data || '').slice(0, 8000) : ''; })
          .catch(function() { return ''; });
      } catch (e) {}
    }

    Promise.all([_lmsMemoryPromise, _lmsDataPromise]).then(async function(results) {
      var _memCtx = results[0];
      var _acpData = results[1];

      // Build ephemeral messages for this request (don't mutate persistent openLLMessages)
      var _lmsRequestMsgs = openLLMessages.slice();
      var _extraCtx = '';
      if (_memCtx) _extraCtx += _memCtx + '\n\n';
      if (_acpData) {
        _extraCtx += '[Data Retrieved]\n' + _acpData + '\n\n' +
          'Use the data above as authoritative live results. ' +
          'Do not claim the data is missing or unavailable when [Data Retrieved] is present. ' +
          'Answer directly from [Data Retrieved].\n';
      }
      if (_extraCtx && _lmsRequestMsgs.length > 0 && _lmsRequestMsgs[0].role === 'system') {
        _lmsRequestMsgs[0] = { role: 'system', content: _extraCtx + _lmsRequestMsgs[0].content };
      }
      var _lmsPromptBudget = EvaPromptBudget.compactMessages(_lmsRequestMsgs.concat([
        { role: "user", content: sQuestion }
      ]), { budget: 10000, recentTurns: 6 });

                // Document the user's message (match chat-bubble UI and sanitize)
                document.getElementById("txtMsg").innerHTML = "";
                (function appendUserBubble(raw){
                    const safe = (function escapeHtmlLite(str){
                        return String(str)
                            .replace(/&/g, '&amp;')
                            .replace(/</g, '&lt;')
                            .replace(/>/g, '&gt;')
                            .replace(/"/g, '&quot;')
                            .replace(/'/g, '&#39;');
                    })(raw).replace(/\n/g, '<br>');
                    const wrap = '<div class="chat-bubble user-bubble">' + '<span class="user">You:</span> ' + safe + '</div>';
                    const out = document.getElementById("txtOutput");
                    out.innerHTML += wrap;
                    out.scrollTop = out.scrollHeight;
                })(sQuestion);

    var _lmsBaseUrl = (typeof getLmStudioBaseUrl === 'function') ? getLmStudioBaseUrl() : 'http://localhost:1234/v1';
    var _lmsModel = (typeof getLmStudioModel === 'function') ? getLmStudioModel() : '';
    if (!_lmsModel) {
      try {
        var _lmsCatalog = await fetch(_lmsBaseUrl.replace(/\/+$/, '') + '/models', { signal: AbortSignal.timeout(3000) });
        var _lmsCatalogBody = _lmsCatalog.ok ? await _lmsCatalog.json() : {};
        _lmsModel = String((((_lmsCatalogBody || {}).data || [])[0] || {}).id || '').trim();
      } catch (_) {}
    }
    if (!_lmsModel) throw new Error('The SI Harness endpoint did not report a loaded model. Load a model at the endpoint or enter a model override in Settings.');
    const openAIUrl = _lmsBaseUrl.replace(/\/+$/, '') + '/chat/completions';
    const requestOptions = {
        method: "POST",
        headers: { 
            "Content-Type": "application/json",
            ...(typeof getLmStudioApiKey === 'function' && getLmStudioApiKey()
                ? { "Authorization": "Bearer " + getLmStudioApiKey() } : {})
        },
        body: JSON.stringify({
            model: _lmsModel,

            messages: _lmsPromptBudget.messages,
            temperature: 0.7, // Adjust as needed
            max_tokens: (typeof getModelMaxTokens === 'function') ? getModelMaxTokens() : 16384,
        }),
    };

        fetch(openAIUrl, requestOptions)
                .then(response => response.ok ? response.json() : Promise.reject(new Error(`Error: ${response.status}`)))
                .then(async (result) => {
                        var candidate = (result && result.choices && result.choices[0] && result.choices[0].message && result.choices[0].message.content) || '';

                        // Process [[EVA_ACTION]] blocks (file.download, etc.)
                        // so local models get the same capability execution as AIG.
                        var _lmsActions = [];
                        var _lmsDeferredSignal = false;
                        if (typeof Cognition !== 'undefined' && Cognition.executeActions) {
                          try {
                            var execRes = await Cognition.executeActions(candidate, { userMessage: sQuestion });
                            candidate = execRes.content;
                            _lmsActions = execRes.actions || [];
                          } catch (_) {}
                        }
                        if (typeof Cognition !== 'undefined' && Cognition.ensureAgentLaunch) {
                          try {
                            var launchResult = await Cognition.ensureAgentLaunch({
                              userMessage: sQuestion,
                              content: candidate,
                              actions: _lmsActions
                            });
                            candidate = launchResult.content;
                            _lmsDeferredSignal = !!launchResult.deferredSignal;
                          } catch (_) {}
                        }

                        // Render via unified renderer
                        const out = document.getElementById("txtOutput");
                        await renderEvaResponse(candidate, out, {
                          signalAuthorized: !_lmsDeferredSignal && !!(signalContext && signalContext.authorized),
                          signalMessage: _lmsDeferredSignal ? '' : (signalContext ? signalContext.message : ''),
                          signalRequest: sQuestion,
                          nativeRequest: sQuestion,
                          turnId: turnId,
                          signalContext: signalContext
                        });
                        if (typeof reportCompletionTruncation === 'function') reportCompletionTruncation(result);

                        // Keep the global last-response synced so Auto Speak
                        // and other consumers do not pick up a stale prior turn.
                        if (typeof lastResponse !== 'undefined') {
                          lastResponse = candidate;
                        }

                        // Update conversation history
                        openLLMessages.push({ role: "user", content: sQuestion });
                        openLLMessages.push({ role: "assistant", content: candidate });
                        localStorage.setItem("openLLMessages", JSON.stringify(openLLMessages));

                        // Auto-speak
                        const checkbox = document.getElementById("autoSpeak");
                        if (checkbox && checkbox.checked) {
                            speakText();
                            const audio = document.getElementById("audioPlayback");
                            if (audio) audio.setAttribute("autoplay", true);
                        }

                        // --- Cognition: Post-response reflection ---
                        try {
                          var _brUrl = (typeof getACPBridgeUrl === 'function') ? getACPBridgeUrl() : 'http://localhost:8888';
                          fetch(_brUrl.replace(/\/+$/, '') + '/v1/memory/reflect', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                              user_message: sQuestion.substring(0, 500),
                              assistant_message: candidate.substring(0, 500),
                              model: 'lm-studio',
                              session_id: sessionId,
                              turn_id: turnId
                            }),
                            signal: AbortSignal.timeout(5000)
                          }).catch(function() {});
                        } catch (e) {}
                })
        .catch(error => {
            console.error("Error:", error);
          document.getElementById("txtOutput").innerHTML += '<span class="error">Error: </span>' + escapeHtml(error.message || String(error)) + "<br>\n";
        });
    }); // end Promise.all
}
