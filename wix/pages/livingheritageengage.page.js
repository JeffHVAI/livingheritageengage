import wixLocationFrontend from 'wix-location-frontend';
import wixWindowFrontend from 'wix-window-frontend';
import { submitFeedback } from 'backend/feedback';

$w.onReady(function () {
    const htmlEmbed = $w('#htmlLanding');

    htmlEmbed.onMessage(async (event) => {
        const msg = event.data;
        if (!msg || typeof msg !== 'object') return;

        if (msg.type === 'VOTE' && msg.payload) {
            const { vote, id } = msg.payload;
            try {
                await submitFeedback(msg.payload);
            } catch (err) {
                console.error('Vote persistence failed:', err);
            }
            wixLocationFrontend.to(
                `/feedback?vote=${encodeURIComponent(vote || '')}&id=${encodeURIComponent(id || '')}`
            );
            return;
        }

        if (msg.type === 'COPY_SITE') {
            const url = msg.url || 'https://hoververse.ai/';
            try {
                await wixWindowFrontend.copyToClipboard(url);
                htmlEmbed.postMessage({ type: 'COPY_RESULT', ok: true, url });
            } catch (err) {
                htmlEmbed.postMessage({ type: 'COPY_RESULT', ok: false, url });
            }
        }
    });
});
