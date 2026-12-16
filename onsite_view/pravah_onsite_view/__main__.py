import logging

from pravah_onsite_view.page_server import PageServer

PAGE_LISTEN_ADDRESS = ("10.42.0.1", 80)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    PageServer(PAGE_LISTEN_ADDRESS).serve_forever()


if __name__ == "__main__":
    main()
