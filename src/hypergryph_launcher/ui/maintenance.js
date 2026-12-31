(() => {
  const { vue, antd } = globalThis.__AUTO_MAS_HOST__
  const { h } = vue
  const { Progress, Space, Tag } = antd

  globalThis.__AUTO_MAS_PLUGIN_MODULE__ = {
    props: { panel: { type: Object, required: true } },
    setup({ panel }) {
      return () => {
        const { update, progress } = panel.values.value.ui?.maintenance ?? {}
        if (update?.state !== 'running') return null

        const status = progress?.phase ?? 'running'
        const percent = Number.parseFloat(progress?.percent)
        const label = panel.t(`panel.maintenance.${update.device}`)
        return h('div', { role: 'status' }, [
          h(Space, { wrap: true }, {
            default: () => [
              label,
              h(Tag, { color: 'processing' }, {
                default: () => panel.t(`panel.maintenance.${status}`),
              }),
              update.launcherVersion ? `v${update.launcherVersion}` : null,
            ],
          }),
          percent >= 0 && percent <= 100
            ? h(Progress, { percent, size: 'small', status: 'active', 'aria-label': label })
            : null,
        ])
      }
    },
  }
})()
