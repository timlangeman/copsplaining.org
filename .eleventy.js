module.exports = function (eleventyConfig) {
  eleventyConfig.addGlobalData("youtubeApiKey", process.env.YOUTUBE_API_KEY || "");
  eleventyConfig.addGlobalData(
    "phraseApiUrl",
    process.env.PHRASE_API_URL ||
      (process.env.ELEVENTY_PRODUCTION === "true" ? "" : "http://127.0.0.1:8000")
  );
  eleventyConfig.addPassthroughCopy("assets/images/verbal-judo.jpg");
  eleventyConfig.addPassthroughCopy("assets/js/database-app.js");
  eleventyConfig.addPassthroughCopy({
    "assets/images/youtube_logo_mini.png": "assets/images/youtube_icon.png",
  });
};
