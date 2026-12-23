import { useEffect, useRef, useState } from 'react'

type Msg = { role: 'user' | 'bot'; text: string }
type Cart = { items: { dish_id: string; name: string; qty: number; line_total: number; calories_kcal: number }[];
              total: number; total_calories_kcal?: number } | null

const api = async (path: string, token: string, body?: unknown) => {
  const r = await fetch(path, { method: body ? 'POST' : 'GET',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: body ? JSON.stringify(body) : undefined })
  return r.json()
}

export default function App() {
  const [token, setToken] = useState(localStorage.getItem('twiggy_token') || '')
  const [email, setEmail] = useState(''); const [password, setPassword] = useState('')
  const [msgs, setMsgs] = useState<Msg[]>([{ role: 'bot', text: 'Hi, I am Genie. What would you like to eat?' }])
  const [input, setInput] = useState(''); const [cart, setCart] = useState<Cart>(null)
  const [preview, setPreview] = useState<any>(null); const [trace, setTrace] = useState<string[]>([])
  const [group, setGroup] = useState<any>(null); const [status, setStatus] = useState('')
  const bottom = useRef<HTMLDivElement>(null)
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: 'smooth' }) }, [msgs])
  useEffect(() => { const code = new URLSearchParams(location.search).get('group')
    if (code && token) api(`/api/groups/${code}`, token).then(setGroup) }, [token])

  const auth = async (path: string) => {
    const out = await api(path, '', { email, password,
      profile: { diet: 'veg', allergens: [], city: 'Delhi', budget: 1000 } })
    if (out.token) { setToken(out.token); localStorage.setItem('twiggy_token', out.token) }
  }
  const send = async (text: string) => {
    if (!text.trim() || !token) return
    setMsgs(m => [...m, { role: 'user', text }]); setInput(''); setTrace([])
    const r = await fetch('/api/genie/chat/stream', { method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({ message: text }) })
    const reader = r.body!.getReader(); const dec = new TextDecoder(); let buf = ''
    while (true) { const { done, value } = await reader.read(); if (done) break
      buf += dec.decode(value, { stream: true }); const parts = buf.split('\n\n'); buf = parts.pop()!
      for (const part of parts) { const ev = part.match(/event: (\w+)/)?.[1]
        const data = part.match(/data: (.*)/s)?.[1]; if (!data) continue
        const o = JSON.parse(data)
        if (ev === 'tool') setTrace(t => [...t, `${o.tool} ${o.stage}`])
        if (ev === 'cart') setCart(o)
        if (ev === 'final') { setMsgs(m => [...m, { role: 'bot', text: o.reply }])
          setCart(o.cart); setPreview(o.preview) } } }
  }
  const approve = async () => {
    const out = await api('/api/genie/approve', token,
      { confirmation_id: preview.confirmation_id, approved: true })
    setPreview(null)
    setMsgs(m => [...m, { role: 'bot', text: out.order_id
      ? `Order placed: ${out.order_id} · ₹${out.total}` : (out.message || out.error) }])
    if (out.order_id) track(out.order_id)
  }
  const track = async (orderId: string) => {
    const r = await fetch(`/api/orders/${orderId}/track`,
      { headers: { Authorization: `Bearer ${token}` } })
    const reader = r.body!.getReader(); const dec = new TextDecoder(); let buf = ''
    while (true) { const { done, value } = await reader.read(); if (done) break
      buf += dec.decode(value, { stream: true }); const parts = buf.split('\n\n'); buf = parts.pop()!
      for (const part of parts) { const data = part.match(/data: (.*)/s)?.[1]
        if (data) setStatus(JSON.parse(data).status.replace(/_/g, ' ')) } }
  }
  const voice = () => { const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition
    if (!SR) return; const rec = new SR(); rec.lang = 'en-IN'
    rec.onresult = (e: any) => send(e.results[0][0].transcript); rec.start() }
  const createGroup = async () => { const g = await api('/api/groups', token, {})
    setGroup({ ...g, items: [], total: 0, link: location.origin + g.share_path }) }

  if (!token) return (<div className="min-h-screen grid place-items-center bg-orange-50">
    <div className="bg-white p-8 rounded-2xl shadow w-80 space-y-3">
      <h1 className="text-2xl font-bold">Twiggy Genie</h1>
      <input className="border rounded w-full p-2" placeholder="Email" value={email}
        onChange={e => setEmail(e.target.value)} />
      <input className="border rounded w-full p-2" type="password" placeholder="Password"
        value={password} onChange={e => setPassword(e.target.value)} />
      <button className="bg-orange-600 text-white rounded w-full p-2"
        onClick={() => auth('/api/auth/login')}>Log in</button>
      <button className="border rounded w-full p-2"
        onClick={() => auth('/api/auth/signup')}>Sign up</button>
    </div></div>)

  return (<div className="min-h-screen bg-orange-50 flex flex-col md:flex-row">
    <main className="flex-1 flex flex-col max-w-2xl mx-auto w-full p-4">
      <h1 className="text-2xl font-bold mb-3">Twiggy Genie</h1>
      <div className="flex-1 space-y-2 overflow-y-auto">
        {msgs.map((m, i) => <div key={i} className={m.role === 'user' ? 'text-right' : ''}>
          <span className={`inline-block px-3 py-2 rounded-2xl whitespace-pre-wrap ${
            m.role === 'user' ? 'bg-orange-600 text-white' : 'bg-white shadow'}`}>{m.text}</span></div>)}
        {trace.length > 0 && <div className="text-xs text-gray-500">{trace.join(' → ')}</div>}
        <div ref={bottom} />
      </div>
      {preview && <button onClick={approve}
        className="bg-green-600 text-white rounded-xl p-3 my-2">
        Approve order · ₹{preview.total} · ~{preview.total_calories_kcal} kcal</button>}
      <form className="flex gap-2 mt-2" onSubmit={e => { e.preventDefault(); send(input) }}>
        <input className="flex-1 border rounded-xl p-3" value={input}
          onChange={e => setInput(e.target.value)} placeholder="Order something spicy under 300…" />
        <button type="button" onClick={voice} className="border rounded-xl px-3 bg-white">🎤</button>
        <button className="bg-orange-600 text-white rounded-xl px-4">Send</button>
      </form>
    </main>
    <aside className="w-full md:w-80 p-4 space-y-4">
      <section className="bg-white rounded-2xl shadow p-4">
        <h2 className="font-semibold">Cart</h2>
        {cart?.items?.map(i => <div key={i.dish_id} className="flex justify-between text-sm">
          <span>{i.qty}× {i.name}</span><span>₹{i.line_total} · {i.calories_kcal} kcal</span></div>)}
        <div className="font-bold mt-2">Total ₹{cart?.total ?? 0}
          {cart?.total_calories_kcal ? ` · ~${cart.total_calories_kcal} kcal` : ''}</div>
      </section>
      <section className="bg-white rounded-2xl shadow p-4">
        <h2 className="font-semibold">Group order</h2>
        <button onClick={createGroup} className="border rounded px-3 py-1 mt-1">Create group link</button>
        {group?.link && <div className="text-xs break-all mt-2">{group.link}</div>}
        {group?.items?.map((i: any, k: number) => <div key={k} className="text-sm">
          {i.qty}× {i.name} — ₹{i.line_total}</div>)}
      </section>
      {status && <section className="bg-white rounded-2xl shadow p-4">
        <h2 className="font-semibold">Order status</h2><div className="capitalize">{status}</div>
      </section>}
    </aside>
  </div>)
}
