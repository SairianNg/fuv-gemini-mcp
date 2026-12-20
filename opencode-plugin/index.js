export default {
  id: "fuv-chat-context",
  async setup(ctx) {
    await ctx.session.hook("model.request", async (event) => {
      if (event.kind !== "primary") return
      const chat = await ctx.session.get({ sessionID: event.sessionID })
      event.headers["x-fuv-folder"] = encodeURIComponent(chat.directory || ctx.location.directory)
      event.headers["x-fuv-chat"] = event.sessionID
    }, { providerID: "fuv" })
  },
}
