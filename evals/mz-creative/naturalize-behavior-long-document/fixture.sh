#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# Over the chunking threshold: nine H2 sections, one fact each, and em dashes in two of them.
cat >handbook.md <<'EOF'
# Harbourline Studio staff handbook

## Working hours

In today's fast-paced creative industry, flexibility is more than a perk. At Harbourline Studio, we believe that a healthy balance between work and life is the foundation of great design. Our approach to working hours is built on trust, and it empowers every member of the team to do their best work in a way that suits them and their circumstances.

That being said, collaboration remains at the heart of everything we do. To make sure people can find each other when it counts, core hours run from 10:00 to 16:00, Monday to Friday. During core hours you are expected to be reachable on chat and available for meetings. Outside core hours, you are free to arrange your day as you see fit, as long as your work gets done and your team knows when to expect you.

It is important to note that core hours are not a measure of productivity. They are simply a shared window that makes it easier to plan reviews, client calls and studio critiques. If you need to step away during core hours for an appointment, a school run or anything else, let your team lead know and update your calendar. Nobody will ask you to justify it.

We also recognise that some roles, such as client services, may need cover at other times. In those cases your team lead will agree a rota with you in advance, and the rota will be shared with the rest of the studio. Ultimately, our goal is to create an environment where everyone feels trusted, supported and able to thrive.

## Getting paid

Getting paid accurately and on time is a cornerstone of a positive employee experience. We understand how much predictable pay means to you and your family, and our finance team works tirelessly to make the process as seamless as possible from start to finish.

Payday is the 25th of each month — if that date falls on a weekend or a bank holiday, you will be paid on the last working day before it. Your payslip will be available in the payroll portal two days before payday, and you will receive an email when it is ready to view.

It is worth mentioning that any changes to your bank details must be submitted through the portal by the 10th of the month to take effect for that month's pay. Changes submitted after that will be applied the following month. This helps the finance team avoid errors and ensures that your money always reaches the right account.

If you believe there is a mistake on your payslip, please raise it with the finance team as soon as possible. They will look into it within five working days and, where an underpayment is confirmed, correct it in a separate payment rather than waiting for the next payroll run. Overpayments are recovered by agreement, never automatically.

Furthermore, the portal holds your payslips for the past six years, so you can download them whenever you need them for a mortgage application, a tax return or your own records.

## Holidays

Time away from work is essential for rest, creativity and overall wellbeing. At Harbourline, we actively encourage everyone to take their full holiday allowance and to truly switch off while they are away.

Every full-time employee receives 28 days of paid holiday each year, including bank holidays. Part-time colleagues receive the same allowance pro rata, calculated from their contracted hours. The holiday year runs from January to December, and your remaining balance is always visible in the HR system.

To book time off, submit a request in the HR system at least two weeks in advance for anything longer than three days. Shorter breaks can be booked with less notice, provided your team lead agrees and project deadlines are covered. Requests are approved on a first-come, first-served basis when several people in the same team ask for the same dates.

It is important to note that you can carry over up to five unused days into the first quarter of the next year. Any days not used by the end of March will be lost, so plan ahead and keep an eye on your balance.

During the week between Christmas and New Year the studio closes completely. Those days are part of your allowance, and the HR system books them for you automatically at the start of each year, so you never need to request them yourself.

## Sick leave

Your health always comes first. If you are unwell, we want you to rest and recover without feeling any pressure to log on or answer messages from colleagues.

If you are too ill to work, call your team lead before 9:30 on the first day of your absence. A phone call is preferred to a message, because it allows your team lead to understand how you are feeling and to rearrange any urgent work. If you cannot reach your team lead, call the studio manager instead.

For absences of up to seven calendar days, you can self-certify by completing a short form in the HR system when you return. For longer absences, you will need a fit note from your doctor, which you can upload to the HR system or send to the studio manager directly.

It is worth noting that the studio pays full salary for the first four weeks of sickness absence in any rolling twelve-month period. After that, statutory sick pay applies. If you have a long-term condition, please talk to the studio manager in confidence so that we can agree any adjustments that will help you at work.

When you come back after a longer absence, your team lead will arrange a short return-to-work conversation to check how you are and whether a phased return would make sense.

## Expenses

We understand that work sometimes requires you to spend your own money, and we want the expenses process to be as quick and painless as possible for everyone involved.

You can claim back reasonable costs for travel to client sites, accommodation on overnight trips, meals while travelling and materials bought for a specific project. Everyday commuting to the studio is not covered, and neither are personal items, even when they are used for work from time to time.

All claims must be submitted through the expenses app with a photo of each receipt within 30 days of the purchase. Claims submitted after that will only be paid with the approval of the studio manager. Your team lead will review each claim within a week, and approved claims are paid with your next salary.

Mileage for trips in your own car is paid at the standard rate set by the tax office, and parking at client sites can be claimed with a receipt. Taxis are fine late at night or when you are carrying heavy equipment, but for most journeys we ask you to use public transport where it is practical to do so.

Moreover, it is important to note that hotel bookings should be made through the shared travel account wherever possible. This allows the studio to benefit from negotiated rates and makes it far easier to find you in an emergency while you are away from home.

If you are unsure whether something can be claimed, ask before you spend the money. It is always easier to agree a cost in advance than to sort out a disputed claim afterwards, and the finance team is happy to answer questions.

## Equipment

Having the right tools is crucial to doing great work. That is why we provide every member of the team with a modern setup that is tailored to their role and kept in good condition throughout their time with us.

On your first day you will receive a laptop, a monitor, a keyboard, a mouse and a headset. Designers also receive a drawing tablet and a calibrated display. Your laptop is replaced every 3 years — or sooner if it stops meeting the needs of your work — and the old one is wiped and recycled through our certified partner.

You are responsible for looking after the equipment you are given. Keep it clean, carry it in the padded bag we provide, and never leave it unattended in a car or a public place. If something breaks or goes missing, report it to the IT desk straight away so that it can be repaired or replaced quickly.

Accessories such as chargers, adapters and cables can be collected from the IT desk at any time without a request, and spare headsets are kept in the cupboard by the kitchen for anyone who forgets theirs.

It is worth mentioning that you may install software you need for your work, provided it comes from a trusted source and does not require a paid licence. Paid software must be requested through the IT desk, which keeps track of every licence the studio holds.

When you leave the studio, all equipment must be returned on or before your last day. The IT desk will arrange a courier collection if you work remotely, so you do not need to post anything yourself.

## Security

Protecting our clients' work and our own systems is a responsibility we all share. A single weak password or careless click can put months of work at risk, so we ask everyone to follow a few simple rules every day.

Every account you use for studio work must have a password of at least 14 characters, and you must never reuse a password across services. The studio provides a password manager for this purpose, and it is the only approved place to store work passwords. Two-factor authentication must be switched on for every service that supports it.

It is important to note that client files must only be stored in the studio's shared drive or in the client's own systems. Personal cloud accounts, USB sticks and email attachments to personal addresses are not permitted for client material under any circumstances.

If you receive a message that looks suspicious, do not click any links or open any attachments. Forward it to the IT desk and delete it. If you think you may have clicked something harmful, tell the IT desk at once. Nobody will be blamed for reporting a mistake quickly, and early reports make a real difference to how much damage can be done.

Finally, lock your screen whenever you step away from your desk, even for a minute, and make sure visitors to the studio are always accompanied by a member of staff.

## Remote work

Hybrid working has transformed the way we collaborate, and we are committed to making it work for everyone. We believe that the best ideas come from a healthy mix of focused time at home and creative time together in the studio.

Most roles can be done remotely for part of the week. Each team agrees its own studio days, so that people who work closely together are in at the same time. Colleagues who live in the north of England can work from our partner space in Leeds on any day, which is useful for client meetings in the region.

When you work from home, you are expected to have a quiet space, a reliable internet connection and a setup that is safe to work at for a full day. The studio will contribute towards a desk chair and a second monitor if you do not already have them, and the IT desk can advise on what to buy.

It is worth noting that working abroad, even for a short period, has tax and insurance implications for both you and the studio. Any request to work from another country must be approved in writing by the studio manager at least one month before you travel.

Above all, remote work relies on clear communication. Keep your calendar up to date, say when you are stepping away, and make sure your team always knows the best way to reach you during core hours.

## Leaving the studio

While we hope you will stay with us for a long time, we understand that careers evolve and that people sometimes need to move on to new challenges. When that time comes, we want the process to be smooth, respectful and positive for everyone.

If you decide to resign, please tell your team lead first and then confirm your resignation in writing to the studio manager. Once you have passed your probation period, the notice period is 6 weeks, unless your contract states otherwise. During your notice period you will be expected to complete or hand over your current work.

Your team lead will agree a handover plan with you, covering open projects, client contacts and any files that only you can access. It is important to note that all client material must be moved to the shared drive before your last day.

Any holiday you have not taken by your leaving date will be paid with your final salary. If you have taken more holiday than you have earned, the difference will be deducted from that same payment, and the finance team will show the calculation on your final payslip.

Finally, we will invite you to a short exit conversation with someone outside your team. It is entirely optional, but the feedback we receive in these conversations helps us make Harbourline a better place to work for everyone who comes after you.
EOF
