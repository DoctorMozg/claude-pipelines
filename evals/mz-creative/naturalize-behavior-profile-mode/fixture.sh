#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
mkdir -p samples
# Two registers from one writer: client emails and chat with a friend, where ":)" and "anyway" recur.
cat >samples/client_1.md <<'EOF'
Hi Joanna,

Thanks for sending over the revised floor plan on Tuesday. I've gone through it with Mark, and we're happy with the changes to the kitchen and the larger window in the study.

There are two points we'd like to settle before you send it to the builder. First, the plan still shows the radiator on the north wall of the living room. We agreed in our meeting on 12 May that it would move to the wall under the window, so could you update that? Second, the door between the hall and the utility room opens inwards on the drawing. We'd prefer it to open outwards, because the washing machine will sit right behind it.

On the budget, I understand the larger window adds around £1,800. We're fine with that, as long as the total stays under the £46,000 we discussed. If it looks like it will go over, please let us know before ordering anything, and we can talk about where to save.

We're away from 3 June to 10 June. If you need a decision while we're gone, Mark will have his phone, but email is easier for me to keep track of. I'll check it in the evenings.

Could you also send a rough timeline for the first phase? We'd like to plan when to move the furniture out of the ground floor, and our neighbours have asked when the skip will arrive.

Thanks again for all the work on this. It's coming together nicely, and we're both looking forward to seeing it start.

Best wishes,
Helen
EOF
cat >samples/client_2.md <<'EOF'
Hi Joanna,

I hope the site visit went well yesterday. Mark mentioned you'd found some damp near the back door, and I wanted to ask about it before we lose track.

How serious is it? If it needs fixing before the builder starts, we'd rather know now than halfway through the work. Could you send us a short note on what you found, what you think is causing it, and a rough idea of cost? Photos would help too, since neither of us has been round the back since the fence went up.

We've also had a quote from the electrician for moving the sockets in the kitchen. It came in at £2,350, which is a bit more than we expected. Is that in line with what you'd see on other jobs? We don't want to haggle for the sake of it, but we'd like to know whether it's fair before we accept.

On the timeline you sent, the first phase finishing on 18 July works for us. We'll have the ground floor cleared by the end of June. Mark's brother has offered his van, so that part should be easy.

One more small thing. The tiles we picked for the bathroom are now out of stock. The shop suggested a similar one in a slightly darker grey. I've attached a photo. We're happy to go with it unless you think it'll clash with the floor.

Thanks for keeping all of this moving. Let us know if you need anything from our side this week.

Best wishes,
Helen
EOF
cat >samples/chat_1.md <<'EOF'
hey are you still up for climbing on thursday?
yeah, 7 ok?
7 works
cool, i'll book the wall
did you get your shoes resoled
not yet lol, the shop was shut
ah annoying
anyway they should be fine for one more session
true
are we bringing the rope or using theirs
theirs, mine's at my sister's
fair
oh and tom might come
nice, haven't seen him in ages
he's been away for work
anyway i'll ask him tonight
sounds good :)
what time does it close
10 i think
ok so we've got 3 hours
plenty
last time we left at 9 and still did everything
haha yeah
do you want food after
yes always
the noodle place?
the noodle place :)
deal
i'll be a bit late, train is slow on thursdays
no worries, i'll warm up
can you grab chalk if you pass the shop
sure
ta
anyway how was your weekend
quiet, mostly sleeping
same honestly
right, gotta go, meeting
see you thursday :)
see ya
EOF
cat >samples/chat_2.md <<'EOF'
morning! did you see the email from the landlord
no what did it say
they're fixing the boiler on monday
finally
someone has to be in between 8 and 12
i can't, i'm at work
i can do it, working from home anyway
amazing thank you :)
np
also the bins go out tonight
on it
did you pay the internet bill
yes on friday
ok great
anyway i was thinking we should get a new sofa
haha the old one is fine
it's really not
fair, the springs are going
let's look this weekend
saturday?
saturday works
there's a sale at the place near the station
oh nice
we could get lunch there too
yes :)
anyway i need to run, call at 10
good luck
thanks, it's the big one
you'll be fine
will report back
how did it go
really well actually
told you :)
drinks later?
yes please
7 at the usual?
see you there
bring your card, it's your round
haha fine
EOF
