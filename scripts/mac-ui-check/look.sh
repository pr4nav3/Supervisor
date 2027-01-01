# Testing branch only. The states without the voice cards' own check, so a faulty row gets its
# picture too, and one more: right after a hello.
sed -e 's|^const cardsHold = (d, when) => {|&\n  if (d) return 0;|' -e 's|^  \["voice-five", |  ["voice-after-hello", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '"'"'[data-action="open-voice-settings"]'"'"'); await sleep(800); const c = d.querySelector(".voice-card:has(.voice-card-line)").classList; c.add("is-speaking"); await sleep(300); c.remove("is-speaking"); }],\n&|' scripts/mac-ui-check/states.js
