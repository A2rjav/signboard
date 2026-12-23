# Read-back test: live run, 23 Dec 2026

Unedited output of one real run on the local hub (WhatsApp simulator, Twilio off), models `gemini-3.5-flash` with `gemini-3.5-flash-lite` as the fallback (the run does not record which one answered each call).
Input: the synthetic demo rate card `demo/shree_salon.png` and the typed owner rules shown below. The owner here is a team member, not a real shop owner.
The first attempt at the check failed on a model outage (HTTP 503) and the owner was asked to reply RETRY; that exchange is included.

## Conversation (owner side)

**Owner** (17:08:20 IST)

```
Shaam 6 baje ke baad har service pe 50 rupaye extra lagega. Sunday band rehta hai. Last booking raat 8:30 baje tak.
```

**Signboard** (17:08:20 IST)

```
Saved your rules: Shaam 6 baje ke baad har service pe 50 rupaye extra lagega. Sunday band rehta hai. Last booking raat 8:30 baje tak.
Now send one photo of your shop's price list to get started.
```

**Owner** (17:08:20 IST)

```
[Photo sent]
```

**Signboard** (17:08:20 IST)

```
I read SHREE UNISEX SALON (Indiranagar, Bengaluru) · 10:00-20:00 · Closed: Tue:
1) Haircut (Gents / Ladies) (Gents) ₹300
2) Haircut (Gents / Ladies) (Ladies) ₹500
3) Kids Haircut (Under 12 yrs) ₹200
4) Beard Trim & Styling ₹150
5) Classic Shave ₹120
6) Haircut + Beard Combo ₹400
7) Hair Wash & Blow Dry (Short / Long) (Short) ₹250
8) Hair Wash & Blow Dry (Short / Long) (Long) ₹400
9) Hair Spa (Short / Long) (Short) ₹800
10) Hair Spa (Short / Long) (Long) ₹1200
11) Global Hair Colour (Short / Long) (Short) ₹1500
12) Global Hair Colour (Short / Long) (Long) ₹2400
13) Root Touch-Up ₹900
14) Keratin Treatment (Short / Long) (Short) ₹2500
15) Keratin Treatment (Short / Long) (Long) ₹4000
16) Head Oil Massage (30 min) ₹350
17) Clean-Up Facial ₹700
18) Gold Glow Facial ₹1400
19) Eyebrow & Upper Lip Threading ₹100
Reply 1 to approve, or e.g. 2=200 to fix.
```

**Owner** (17:08:20 IST)

```
1
```

**Signboard** (17:08:20 IST)

```
I have your rules: Shaam 6 baje ke baad har service pe 50 rupaye extra lagega. Sunday band rehta hai. Last booking raat 8:30 baje tak.. Reply 1 to keep them, or send more.
```

**Owner** (17:08:21 IST)

```
1
```

**Signboard** (17:08:21 IST)

```
Checking your prices and rules against the card and your voice note. This can take a minute.
```

**Signboard** (17:08:54 IST)

```
The check could not finish just now. Reply RETRY in a minute.
```

**Owner** (17:09:18 IST)

```
RETRY
```

**Signboard** (17:09:18 IST)

```
Checking your prices and rules against the card and your voice note. This can take a minute.
```

**Signboard** (17:09:39 IST)

```
Checked 10 bookings against your card and voice note: 8 match, 2 to confirm.
1) Haircut (Gents / Ladies) (Gents), Mon 6:00 pm
   Card + your words: Rs 300 · Published: Rs 350
   Reply 1=300 or 1=350, or explain in words.
2) Classic Shave, Mon 8:15 pm
   Card + your words: closed · Published: open, Rs 170
   Reply 2=closed or 2=open, or explain in words.
```

**Owner** (17:09:47 IST)

```
1=350
```

**Signboard** (17:09:47 IST)

```
Thanks! Please answer the remaining item(s):
Checked 10 bookings against your card and voice note: 9 match, 1 to confirm.
2) Classic Shave, Mon 8:15 pm
   Card + your words: closed · Published: open, Rs 170
   Reply 2=closed or 2=open, or explain in words.
```

**Owner** (17:09:47 IST)

```
2=open
```

**Signboard** (17:09:48 IST)

```
You're live ✅ (10/10 checked, approved by owner on 2026-12-23) Booking link: http://127.0.0.1:8801/s/live-test-salon-5. AI assistants can now find you via MCP (http://127.0.0.1:8801/s/live-test-salon-5/mcp).
Tip: Customers often ask for bridal — add prices anytime.
```

## The ten checks

"Card + owner words" is one model call that sees only the photo and the owner's words. "Published" is the quote the connector gives a customer (no model).

| # | Booking asked | Card + owner words | Published | Result |
|---|---|---|---|---|
| 1 | Haircut (Gents / Ladies) (Gents) on Tuesday at 11:00 am | closed | closed | match |
| 2 | Haircut (Gents / Ladies) (Gents) on Saturday at 10:00 am | open, Rs 300 | open, Rs 300 | match |
| 3 | Haircut (Gents / Ladies) (Gents) on Saturday at 7:30 pm | open, Rs 350 | open, Rs 350 | match |
| 4 | Haircut (Gents / Ladies) (Gents) on Monday at 6:00 pm | open, Rs 300 | open, Rs 350 | flagged, settled by owner |
| 5 | Haircut (Gents / Ladies) (Ladies) on Monday at 6:30 pm | open, Rs 550 | open, Rs 550 | match |
| 6 | Beard Trim & Styling on Monday at 8:30 pm | open, Rs 200 | open, Rs 200 | match |
| 7 | Classic Shave on Monday at 8:15 pm | closed | open, Rs 170 | flagged, settled by owner |
| 8 | Kids Haircut (Under 12 yrs) on Tuesday at 11:00 am | closed | closed | match |
| 9 | Head Oil Massage (30 min) on Sunday at 11:00 am | closed | closed | match |
| 10 | Haircut + Beard Combo on Wednesday at 12:00 pm | open, Rs 400 | open, Rs 400 | match |


Stored report: 10 of 10 checked, 2 of them settled by the owner, shop published as "10/10 checked, approved by owner on 2026-12-23".
