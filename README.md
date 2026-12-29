# 360-CLI

### Official CLI for 360 - all utilities in your terminal.

## Commands

`360 search {QUERY}`
`360 ai {PROMPT}`
`360 weather {CITY}`
`360 news`
`360 stocks {TICKER}`
`360 translate {TEXT}`
`360 shorten {URL}`
`360 define {WORD}`
`360 convert {VALUE} FROM {TO}`
`360 net`
`360 repo`
`360 login`
`360 logout`
`360 chat`
`360 history`
`360 status`
`360 settings`
`360 offline`

## New 360-native utilities

`360 define {WORD}` - dictionary lookup using the same public dictionary service used by 360 Search.

`360 convert {VALUE} FROM {TO}` - instant unit conversion for length, weight, volume, speed, Celsius/Fahrenheit/Kelvin, and common aliases.

`360 net` - network diagnostics based on the 360 Security Center checks: public IP, external endpoint latency, and DNS-over-HTTPS resolver results for Cloudflare, Google, and Quad9.

`360 repo` - live GitHub repository stats for 360DigitalCo/360, including stars, forks, open issues, default branch, and total commits.

The interactive menu exposes these as Dictionary, Unit Converter, Network Diagnostics, and Repository.


## Native 360 Chat

The Chat menu item and `360 chat` open a terminal chat client that connects to the same 360 account and Supabase chat rooms as the website. Sign in once with `360 login`; the CLI stores a refresh token in `~/.config/360-cli/chat-session.json` with user-only file permissions. Passwords are never saved. Use `360 logout` to revoke the session on this device.

The terminal client supports the public `#general` room, channels in servers you have joined, existing direct messages, starting a DM with `:dm USERNAME`, joining public servers with `:discover`, and live message updates while the terminal is open. It uses the installed Python standard library and polls for new messages every two seconds. File uploads, voice notes, reactions, and moderation controls remain available on the website.
