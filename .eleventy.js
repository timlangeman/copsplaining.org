module.exports = function (eleventyConfig) {
  eleventyConfig.addPassthroughCopy("assets/images/verbal-judo.jpg");
  eleventyConfig.addPassthroughCopy({
    "assets/images/youtube_logo_mini.png": "assets/images/youtube_icon.png",
  });
};
