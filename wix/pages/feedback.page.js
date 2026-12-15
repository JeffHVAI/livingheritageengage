import wixLocationFrontend from 'wix-location-frontend';
import { submitFeedback } from 'backend/feedback';

$w.onReady(function () {
    const htmlEmbed = $w('#htmlFeedback');
    const query = wixLocationFrontend.query || {};
    const initialVote = query.vote === 'up' || query.vote === 'down' ? query.vote : '';
    const initialId = typeof query.id === 'string' ? query.id : '';

    // Push URL query parameters into the HTML embed once ready
    htmlEmbed.postMessage({
        type: 'INIT_VOTE',
        vote: initialVote,
        id: initialId
    });

    htmlEmbed.onMessage(async (event) => {
        const msg = event.data;
        if (!msg || typeof msg !== 'object') return;

        if (msg.type === 'REQUEST_INIT') {
            htmlEmbed.postMessage({
                type: 'INIT_VOTE',
                vote: initialVote,
                id: initialId
            });
            return;
        }

        if (msg.type === 'VOTE_CHANGE' && msg.payload) {
            try {
                await submitFeedback(msg.payload);
            } catch (err) {
                console.error('Vote update failed:', err);
            }
            return;
        }

        if (msg.type === 'SUBMIT_FEEDBACK' && msg.payload) {
            try {
                const res = await submitFeedback(msg.payload);
                htmlEmbed.postMessage({
                    type: 'SUBMIT_RESULT',
                    ok: Boolean(res && res.ok),
                    error: (res && res.error) || ''
                });
            } catch (err) {
                htmlEmbed.postMessage({
                    type: 'SUBMIT_RESULT',
                    ok: false,
                    error: 'Unable to reach Wix backend. Please try again.'
                });
            }
            return;
        }

        if (msg.type === 'NAVIGATE_HOME') {
            wixLocationFrontend.to('/livingheritageengage');
        }
    });
});
