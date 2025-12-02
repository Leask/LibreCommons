// Create the floating window container
const container = document.createElement('div');
container.id = 'kalos-messenger-container';
document.body.appendChild(container);

// Create the shadow DOM to isolate styles
const shadow = container.attachShadow({ mode: 'open' });

// Inject styles into shadow DOM
const styleLink = document.createElement('link');
styleLink.setAttribute('rel', 'stylesheet');
styleLink.setAttribute('href', chrome.runtime.getURL('styles.css'));
shadow.appendChild(styleLink);

// Create the main wrapper
const wrapper = document.createElement('div');
wrapper.classList.add('kalos-floating-window');
shadow.appendChild(wrapper);

// Header section
const header = document.createElement('div');
header.classList.add('kalos-header');
wrapper.appendChild(header);

const title = document.createElement('div');
title.classList.add('kalos-title');
title.textContent = 'II-Commons';
header.appendChild(title);

const subtitle = document.createElement('div');
subtitle.classList.add('kalos-subtitle');
subtitle.textContent = 'read Markdown version or chat with this paper.';
header.appendChild(subtitle);

// Input area
const input = document.createElement('textarea');
input.placeholder = 'Type your message...';
input.classList.add('kalos-message-input');
wrapper.appendChild(input);

// Send button
const sendBtn = document.createElement('button');
sendBtn.textContent = 'Send';
sendBtn.classList.add('kalos-send-btn');
wrapper.appendChild(sendBtn);

// Event Listeners

// Expand on focus
input.addEventListener('focus', () => {
  wrapper.classList.add('kalos-expanded');
});

// Shrink on blur (if empty? or just blur? Requirement says "after gaining focus can slightly enlarge".
// Usually we want it to shrink back if user clicks away, unless we want to keep it open.
// Let's shrink on blur for now, but maybe add a small delay to allow button click.)
input.addEventListener('blur', (e) => {
  // Check if the related target is the send button
  if (e.relatedTarget !== sendBtn) {
    wrapper.classList.remove('kalos-expanded');
  }
});

// Send action
sendBtn.addEventListener('click', () => {
  const message = input.value.trim();
  if (message) {
    const targetUrl = `https://commons.kalos.art/#message=${encodeURIComponent(message)}`;
    window.location.href = targetUrl;
  }
});
