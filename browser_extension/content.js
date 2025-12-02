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
wrapper.classList.add('floating-window');
shadow.appendChild(wrapper);

// Create the input area
const input = document.createElement('textarea');
input.placeholder = 'Type your message...';
input.classList.add('message-input');
wrapper.appendChild(input);

// Create the send button
const sendBtn = document.createElement('button');
sendBtn.textContent = 'Send';
sendBtn.classList.add('send-btn');
wrapper.appendChild(sendBtn);

// Event Listeners

// Expand on focus
input.addEventListener('focus', () => {
  wrapper.classList.add('expanded');
});

// Shrink on blur (if empty? or just blur? Requirement says "after gaining focus can slightly enlarge".
// Usually we want it to shrink back if user clicks away, unless we want to keep it open.
// Let's shrink on blur for now, but maybe add a small delay to allow button click.)
input.addEventListener('blur', (e) => {
  // Check if the related target is the send button
  if (e.relatedTarget !== sendBtn) {
     wrapper.classList.remove('expanded');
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
