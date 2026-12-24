import { useEffect, useState } from 'react'

export type Route = 'ask' | 'sources' | 'runs'

const routes: Route[] = ['ask', 'sources', 'runs']

function read(): Route {
  const h = window.location.hash.replace(/^#\/?/, '')
  return (routes as string[]).includes(h) ? (h as Route) : 'ask'
}

export function useHashRoute(): Route {
  const [route, setRoute] = useState<Route>(read)
  useEffect(() => {
    const onChange = () => setRoute(read())
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}
