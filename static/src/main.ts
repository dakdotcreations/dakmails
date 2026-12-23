import Alpine from "alpinejs";
import mask from '@alpinejs/mask'
import anchor from '@alpinejs/anchor'
import collapse from '@alpinejs/collapse'
import focus from '@alpinejs/focus'
 
import './style.css'

import 'htmx.org';
import "htmx-ext-response-targets";

declare global {
  interface Window {
    Alpine: typeof Alpine;
  }
}

window.Alpine = Alpine
// Alpine.plugin(ajax)
Alpine.plugin(mask)
// Alpine.plugin(intersect)
Alpine.plugin(anchor)
Alpine.plugin(collapse)
// Alpine.plugin(morph)
// Alpine.plugin(persist)
Alpine.plugin(focus)

// handle HTMX requests that swap content with Alpine.js
document.addEventListener('htmx:afterSwap', (event: any) => {
    const xDataElements = event.detail.target.querySelectorAll('[x-data]');
    xDataElements.forEach((element: any) => {
        // If Alpine was already initialized on this element, destroy the existing instance
        if (element.__x) {
            element.__x.cleanups.forEach((cleanup: any) => cleanup()); // Cleanup existing Alpine instance
            delete element.__x; // Remove Alpine's reference
        }
        // Re-initialize Alpine
        Alpine.initTree(element);
    });
});
Alpine.start()

document.querySelectorAll<HTMLButtonElement>('.copy, [data-snippet]').forEach(button => {
    button.addEventListener('click', async () => {
        const code = button.hasAttribute('data-snippet') ? button.nextElementSibling : button.previousElementSibling;
        if (!code) return;
        const original = button.innerHTML;
        try {
            await navigator.clipboard.writeText(code.textContent || '');
            button.textContent = 'Copied';
        } catch {
            button.textContent = 'Select and copy manually';
        }
        setTimeout(() => { button.innerHTML = original; }, 1800);
    });
});

document.addEventListener('allauth.error', event => {
    const alert = document.querySelector<HTMLElement>('[data-auth-error]');
    if (alert) {
        event.preventDefault();
        alert.hidden = false;
        alert.textContent = 'Passkey request failed or was cancelled. Try again on the device and domain where you registered your key.';
    }
});
